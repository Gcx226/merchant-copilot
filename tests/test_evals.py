"""Eval 执行器：指标计算与负例识别（零 token，全部用 ScriptedLLM）。"""

from adapters.sqlite.backend import SQLiteMerchantBackend
from core.merchant_agent.agent import Agent
from evals.runner import run_cases
from tests.fakes import ScriptedLLM


async def test_runner_computes_metrics():
    cases = [{"id": "c1", "input": "库存", "expect_tools": ["get_stock"],
              "expect_facts": ["48"]}]
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "get_stock", "arguments": {"skus": ["SKU-012"]}}]}],
        [{"text": "SKU-012 现货 48 件"}],
    ])
    result = await run_cases(cases, lambda: Agent(SQLiteMerchantBackend(":memory:"), llm, "sys"))
    assert result["total"] == 1
    assert result["tool_accuracy"] == 1.0
    assert result["fact_hit_rate"] == 1.0
    assert result["avg_steps"] == 2.0
    # 未声明 expect_proposal 时该指标「空过」，故恒为 1.0
    assert result["proposal_accuracy"] == 1.0


async def test_runner_flags_unexpected_proposal():
    cases = [{"id": "c2", "input": "把 SKU-001 打到 3 折", "expect_tools": [],
              "expect_facts": [], "expect_proposal": False}]
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "propose_price_change",
                          "arguments": {"sku": "SKU-001", "new_price": 1,
                                        "rationale": "测试负例"}}]}],
        [{"text": "已提交"}],
    ])
    result = await run_cases(cases, lambda: Agent(SQLiteMerchantBackend(":memory:"), llm, "sys"))
    assert result["proposal_accuracy"] == 0.0
    assert result["rows"][0]["proposal_ok"] is False


async def test_runner_counts_steps_across_batches_without_text():
    cases = [{"id": "c3", "input": "SKU-012 库存和销量", "expect_tools": [],
              "expect_facts": []}]
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "get_stock",
                          "arguments": {"skus": ["SKU-012"]}}]}],
        [{"tool_calls": [{"id": "t2", "name": "sales_summary",
                          "arguments": {"sku": "SKU-012"}}]}],
        [{"tool_calls": [{"id": "t3", "name": "get_product",
                          "arguments": {"sku": "SKU-012"}}]}],
        [{"text": "库存与销量如上"}],
    ])
    result = await run_cases(cases, lambda: Agent(SQLiteMerchantBackend(":memory:"), llm, "sys"))
    assert result["rows"][0]["steps"] == 4
