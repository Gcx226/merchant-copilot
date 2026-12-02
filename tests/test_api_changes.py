"""审批 API：列表、通过（护栏前置）、驳回。

护栏必须在**审批时刻**按后端当前商品状态评估——这是整套设计的关键：
暂存时合法的提案，若商品在此期间被改价，审批时仍要拦下。
"""

import json

import httpx
import pytest

from adapters.sqlite.backend import SQLiteMerchantBackend
from api.app import create_app
from core.merchant_agent.types import ChangeProposal
from tests.fakes import ScriptedLLM


@pytest.fixture
def setup():
    backend = SQLiteMerchantBackend(":memory:")
    app = create_app(backend=backend, llm=ScriptedLLM([]))
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    return backend, client


def stage(backend, ratio=0.9):
    p = backend.get_product("SKU-001")
    return backend.stage_change(ChangeProposal(
        kind="price", sku="SKU-001", payload={"new_price": round(p.list_price * ratio, 2)},
        rationale="库存高", evidence=["on_hand=380"]))


def audit_rows(backend) -> list[dict]:
    """按写入顺序取全部审计行：断言的是落库事实，不是响应体。"""
    return [dict(r) for r in backend.conn.execute(
        "SELECT change_id, action, actor, detail FROM audit_log ORDER BY id").fetchall()]


async def test_list_pending(setup):
    backend, client = setup
    stage(backend)
    async with client:
        r = await client.get("/changes", params={"status": "pending"})
    assert r.status_code == 200 and len(r.json()["changes"]) == 1


async def test_approve_applies(setup):
    backend, client = setup
    staged = stage(backend)
    new_price = staged.proposal.payload["new_price"]
    async with client:
        r = await client.post(f"/changes/{staged.id}/approve", json={"approver": "ops"})
    assert r.status_code == 200 and r.json()["result"] == "applied"
    # 断言落库状态，而不只是响应体：决策人与商品价都要真的持久化
    decided = backend.get_change(staged.id)
    assert decided.status == "applied"
    assert decided.decided_by == "ops"
    assert backend.get_product("SKU-001").current_price == new_price


async def test_approve_twice_returns_already_decided(setup):
    backend, client = setup
    staged = stage(backend)
    async with client:
        await client.post(f"/changes/{staged.id}/approve", json={"approver": "ops"})
        r = await client.post(f"/changes/{staged.id}/approve", json={"approver": "ops"})
    assert r.json()["result"] == "already_decided"


async def test_guardrail_blocks_bad_discount(setup):
    backend, client = setup
    price_before = backend.get_product("SKU-001").current_price
    staged = stage(backend, ratio=0.5)
    async with client:
        r = await client.post(f"/changes/{staged.id}/approve", json={"approver": "ops"})
    assert r.status_code == 409
    assert r.json()["violations"][0]["rule"] == "min_discount"
    assert backend.get_change(staged.id).status == "pending"
    assert backend.get_product("SKU-001").current_price == price_before  # 商品未动


async def test_guardrail_block_is_audited(setup):
    """spec §9：拒绝需写入 audit_log，不静默失败——被拦下也要留一行可追溯的痕。"""
    backend, client = setup
    price_before = backend.get_product("SKU-001").current_price
    staged = stage(backend, ratio=0.5)
    async with client:
        r = await client.post(f"/changes/{staged.id}/approve", json={"approver": "ops"})

    assert r.status_code == 409 and r.json()["result"] == "guardrail_rejected"
    # 拦下就是拦下：变更仍 pending、商品价未动、没有任何 applied 行
    assert backend.get_change(staged.id).status == "pending"
    assert backend.get_product("SKU-001").current_price == price_before

    rows = audit_rows(backend)
    assert [row["action"] for row in rows] == ["guardrail_blocked"]
    assert rows[0]["change_id"] == staged.id and rows[0]["actor"] == "ops"
    detail = json.loads(rows[0]["detail"])
    assert detail["sku"] == "SKU-001" and detail["kind"] == "price"
    assert [v["rule"] for v in detail["violations"]] == ["min_discount"]


async def test_reject_records_reason(setup):
    backend, client = setup
    staged = stage(backend)
    async with client:
        r = await client.post(f"/changes/{staged.id}/reject",
                              json={"approver": "ops", "reason": "毛利不足"})
    assert r.json()["result"] == "rejected"
    decided = backend.get_change(staged.id)
    assert decided.reject_reason == "毛利不足"
    assert decided.status == "rejected" and decided.decided_by == "ops"


# --- 以下为边界用例：brief 未覆盖，按「未知变更 → 404、已决策 → 409 语义、
# --- 空 approver 拒绝、护栏读审批时刻状态」的约定补测。

async def test_approve_unknown_change_404(setup):
    backend, client = setup
    async with client:
        r = await client.post("/changes/nope/approve", json={"approver": "ops"})
    assert r.status_code == 404
    assert "变更不存在" in r.json()["detail"]


async def test_reject_unknown_change_404(setup):
    backend, client = setup
    async with client:
        r = await client.post("/changes/nope/reject",
                              json={"approver": "ops", "reason": "毛利不足"})
    assert r.status_code == 404
    assert "变更不存在" in r.json()["detail"]


async def test_blank_approver_rejected(setup):
    backend, client = setup
    staged = stage(backend)
    async with client:
        r = await client.post(f"/changes/{staged.id}/approve", json={"approver": "   "})
    assert r.status_code == 422
    assert backend.get_change(staged.id).status == "pending"


async def test_reject_twice_returns_already_decided(setup):
    backend, client = setup
    staged = stage(backend)
    async with client:
        await client.post(f"/changes/{staged.id}/reject",
                          json={"approver": "ops", "reason": "毛利不足"})
        r = await client.post(f"/changes/{staged.id}/reject",
                              json={"approver": "ops", "reason": "毛利不足"})
    assert r.json()["result"] == "already_decided"


async def test_guardrail_reads_product_state_at_approval_time(setup):
    """暂存时合规的提案，若商品在审批前被改价，审批时必须按新价拦下。"""
    backend, client = setup
    staged = stage(backend)  # 以 list_price * 0.9 暂存，相对初始状态完全合规
    # 外部改价：商品现价被降到 list_price * 0.5，提案价相对现价成了大幅上涨
    backend.conn.execute("UPDATE products SET current_price = list_price * 0.5"
                         " WHERE sku = 'SKU-001'")
    backend.conn.commit()
    price_before = backend.get_product("SKU-001").current_price
    async with client:
        r = await client.post(f"/changes/{staged.id}/approve", json={"approver": "ops"})
    assert r.status_code == 409
    assert [v["rule"] for v in r.json()["violations"]] == ["max_increase"]
    assert backend.get_change(staged.id).status == "pending"
    assert backend.get_product("SKU-001").current_price == price_before  # 外部改价也没被覆盖
