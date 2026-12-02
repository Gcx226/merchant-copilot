"""Eval 执行器：拿真实 Agent 跑用例集，算四个指标 + 平均步数。

指标口径：
- `tool_accuracy`：`expect_tools` 是**子集**要求——列出的工具都要被调用，多调不算错；
  空列表即无要求（`set() <= 任意集合` 天然成立）。
- `fact_hit_rate`：`expect_facts` 每条都是最终正文的子串，全部命中才算这一行通过。
- `proposal_accuracy`：`expect_proposal` 缺省不检查；为 true/false 时要求（未）出现
  `propose_*` 提案调用。
- `avg_steps`：模型调用次数的均值 = 工具批次 + 收尾轮，触顶时按 `agent.max_steps` 截断
  （否则会报出 max_steps+1）。

每个用例都新建 agent（`make_agent`），保证用例之间不共享后端状态与消息历史。
"""

from pathlib import Path

import yaml

from core.merchant_agent.agent import Agent

__all__ = ["load_cases", "run_cases"]


def load_cases(path: str | Path) -> list[dict]:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8")) or []


async def _run_one(case: dict, make_agent) -> dict:
    agent = make_agent()
    messages: list[dict] = []
    text_parts: list[str] = []
    tools_called: list[str] = []
    # 一次模型调用可能带回多条工具调用，它们共享同一「批次」，只算一步。
    batches = 0
    prev_was_tool = False
    async for event in agent.stream_turn(messages, case["input"]):
        if event["type"] == "text_delta":
            text_parts.append(event["text"])
            prev_was_tool = False
        elif event["type"] == "tool_call":
            if not prev_was_tool:
                batches += 1
            prev_was_tool = True
            tools_called.append(event["name"])

    # LLM 调用次数 = 工具批次 + 收尾轮；触顶时真实调用数就是 max_steps，故截断。
    steps = min(batches + 1, agent.max_steps)
    output = "".join(text_parts)
    expected_tools = case.get("expect_tools") or []
    called_proposal = any(t.startswith("propose_") for t in tools_called)
    expected_proposal = case.get("expect_proposal")
    return {
        "id": case["id"],
        # 子集判定：空列表退化为 set() <= set(...)，恒真，无需特判
        "tools_ok": set(expected_tools) <= set(tools_called),
        "facts_ok": all(f in output for f in case.get("expect_facts") or []),
        "proposal_ok": expected_proposal is None or called_proposal == expected_proposal,
        "steps": steps,
        "output": output,
        "tools_called": tools_called,
    }


async def run_cases(cases: list[dict], make_agent) -> dict:
    rows = [await _run_one(c, make_agent) for c in cases]
    n = len(rows) or 1
    return {
        "total": len(rows),
        "tool_accuracy": sum(r["tools_ok"] for r in rows) / n,
        "fact_hit_rate": sum(r["facts_ok"] for r in rows) / n,
        "proposal_accuracy": sum(r["proposal_ok"] for r in rows) / n,
        "avg_steps": sum(r["steps"] for r in rows) / n,
        "rows": rows,
    }


if __name__ == "__main__":
    # 手动跑真实模型（需要 API key，会产生 token 成本），测试不会走到这里。
    import asyncio

    from adapters.sqlite.backend import SQLiteMerchantBackend
    from core.merchant_agent.llm import OpenAIChatClient
    from core.merchant_agent.prompt import build_system_prompt

    async def _main():
        cases = load_cases(Path(__file__).with_name("cases.yaml"))
        prompt = build_system_prompt(Path(__file__).parent.parent / "skills")
        backend = SQLiteMerchantBackend(":memory:")
        llm = OpenAIChatClient()
        result = await run_cases(cases, lambda: Agent(backend, llm, prompt))
        print(f"total={result['total']} tool_acc={result['tool_accuracy']:.2f} "
              f"proposal_acc={result['proposal_accuracy']:.2f} "
              f"fact_hit={result['fact_hit_rate']:.2f} avg_steps={result['avg_steps']:.1f}")
        for row in result["rows"]:
            print(f"  {row['id']}: tools={row['tools_called']} "
                  f"ok={row['tools_ok']} facts={row['facts_ok']}")

    asyncio.run(_main())
