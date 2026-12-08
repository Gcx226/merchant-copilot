"""Eval 执行器：拿真实 Agent 跑用例集，算四个指标 + 平均步数。

指标口径：
- `tool_accuracy`：`expect_tools` 是**子集**要求——列出的工具都要被调用，多调不算错；
  空列表即无要求（`set() <= 任意集合` 天然成立）。
- `fact_hit_rate`：`expect_facts` 每条都是最终正文的子串，全部命中才算这一行通过。
- `proposal_accuracy`：`expect_proposal` 缺省不检查；为 true/false 时要求（未）出现
  `propose_*` 提案调用。判定只依据 `propose_*` 工具调用是否发生，故「尝试过但校验失败」
  的调用同样算作 attempted。
- `avg_steps`：模型调用次数的均值——直接数消息历史里的 assistant 消息条数（每次模型调用
  恰好落一条），触顶时按 `agent.max_steps` 截断（否则会报出 max_steps+1）。

每个用例都新建 agent（`make_agent`），保证用例之间不共享后端状态与消息历史。
"""

from pathlib import Path

import yaml

from core.merchant_agent.agent import Agent

__all__ = ["load_cases", "run_cases"]


def load_cases(path: str | Path) -> list[dict]:
    path = Path(path)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if data is None:
        return []
    # 非列表文档（如误写成单个映射）会让后续逐条执行炸得莫名其妙，这里提前报错并带上路径。
    if not isinstance(data, list):
        raise ValueError(f"用例文件应是 YAML 列表，实际为 {type(data).__name__}：{path}")
    return data


async def _run_one(case: dict, make_agent) -> dict:
    agent = make_agent()
    messages: list[dict] = []
    text_parts: list[str] = []
    tools_called: list[str] = []
    async for event in agent.stream_turn(messages, case["input"]):
        if event["type"] == "text_delta":
            text_parts.append(event["text"])
        elif event["type"] == "tool_call":
            tools_called.append(event["name"])

    # `stream_turn` 每次模型调用恰好追加一条 assistant 消息（触顶时还多一条说明），
    # 故直接数 assistant 条数就是真实调用次数；触顶时截断到 max_steps。
    steps = min(sum(1 for m in messages if m.get("role") == "assistant"), agent.max_steps)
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
    rows = []
    for case in cases:
        try:
            rows.append(await _run_one(case, make_agent))
        except Exception as e:
            # 单条用例失败（工具/后端/脚本化模型出错）只记一行负分，不中断整轮评测。
            # 不用 except BaseException：取消与退出信号照常向上传播。
            rows.append({
                "id": case.get("id"),
                "tools_ok": False,
                "facts_ok": False,
                "proposal_ok": False,
                "steps": 0,
                "output": "",
                "tools_called": [],
                "error": f"{type(e).__name__}: {e}",
            })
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
    import sys

    from adapters.sqlite.backend import SQLiteMerchantBackend
    from adapters.sqlite.memory_store import SqliteMemoryStore
    from core.merchant_agent.knowledge import KnowledgeIndex
    from core.merchant_agent.llm import OpenAIChatClient
    from core.merchant_agent.prompt import build_system_prompt

    async def _main():
        cases = load_cases(Path(__file__).with_name("cases.yaml"))
        prompt = build_system_prompt(Path(__file__).parent.parent / "skills")
        knowledge = KnowledgeIndex.build(Path(__file__).parent.parent / "knowledge")
        llm = OpenAIChatClient()
        # 每条用例一个新后端，与测试一致：用例之间不共享库存/提案状态。
        def _make_agent() -> Agent:
            backend = SQLiteMerchantBackend(":memory:")
            return Agent(backend, llm, prompt, knowledge=knowledge,
                         memory_store=SqliteMemoryStore(backend.conn))

        result = await run_cases(cases, _make_agent)
        print(f"total={result['total']} tool_acc={result['tool_accuracy']:.2f} "
              f"proposal_acc={result['proposal_accuracy']:.2f} "
              f"fact_hit={result['fact_hit_rate']:.2f} avg_steps={result['avg_steps']:.1f}")
        for row in result["rows"]:
            # 失败行也要露出原因：只打 ok=False 会把「没执行」伪装成「答错了」
            error = row.get("error")
            print(f"  {row['id']}: tools={row['tools_called']} "
                  f"ok={row['tools_ok']} facts={row['facts_ok']} "
                  f"proposal={row['proposal_ok']}"
                  + (f" error={error}" if error else ""))
        # 每行都带 error 说明一条都没跑起来（通常是没把凭据导出到当前 shell，
        # 构造客户端时即失败）。这种「全灭」必须非零退出，否则空跑会被当成通过。
        if result["rows"] and all("error" in row for row in result["rows"]):
            print("所有用例都未能执行：多为缺少 API 凭据"
                  "（OPENAI_API_KEY / OPENAI_BASE_URL 未导出到当前 shell）")
            sys.exit(1)

    asyncio.run(_main())
