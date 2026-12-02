import json
from datetime import datetime, timedelta

import pytest

from adapters.sqlite.backend import SQLiteMerchantBackend
from core.merchant_agent.errors import AlreadyDecided, ChangeNotFound
from core.merchant_agent.types import ChangeProposal


def make():
    b = SQLiteMerchantBackend(":memory:")
    p = b.get_product("SKU-001")
    staged = b.stage_change(ChangeProposal(
        kind="price", sku="SKU-001", payload={"new_price": round(p.list_price * 0.9, 2)},
        rationale="库存高", evidence=["on_hand=380"]))
    return b, p, staged


def test_apply_updates_price_and_logs_audit():
    b, p, staged = make()
    applied = b.apply_change(staged.id, "ops@acme")
    assert applied.before["current_price"] == p.current_price
    assert b.get_product("SKU-001").current_price == applied.after["current_price"]
    assert b.get_change(staged.id).status == "applied"
    assert b.conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='applied'").fetchone()[0] == 1


def test_apply_is_idempotent():
    b, _, staged = make()
    b.apply_change(staged.id, "ops@acme")
    with pytest.raises(AlreadyDecided):
        b.apply_change(staged.id, "ops@acme")


def test_reject_sets_reason_and_keeps_price():
    b, p, staged = make()
    b.reject_change(staged.id, "ops@acme", "毛利不足")
    c = b.get_change(staged.id)
    assert c.status == "rejected" and c.reject_reason == "毛利不足"
    assert b.get_product("SKU-001").current_price == p.current_price


def test_apply_unknown_change_raises():
    b = SQLiteMerchantBackend(":memory:")
    with pytest.raises(ChangeNotFound):
        b.apply_change("nope", "ops@acme")


# ---- 以下补充分支：状态机与审计明细 ----

def test_apply_records_decided_metadata():
    b, _, staged = make()
    applied = b.apply_change(staged.id, "ops@acme")
    c = b.get_change(staged.id)
    assert c.decided_by == "ops@acme"
    assert c.decided_at is not None
    assert c.decided_at == applied.applied_at
    assert c.reject_reason is None


def test_apply_audit_detail_is_readable_json_with_sku_kind_and_values():
    b, p, staged = make()
    applied = b.apply_change(staged.id, "ops@acme")
    row = b.conn.execute(
        "SELECT actor, created_at, detail FROM audit_log WHERE action='applied'").fetchone()
    assert row["actor"] == "ops@acme"
    # 审计行自带时间戳（_audit 内部 now），与决定时间同一次生效动作，误差在秒级内
    audited_at = datetime.fromisoformat(row["created_at"])
    assert timedelta(0) <= audited_at - applied.applied_at < timedelta(seconds=1)
    detail = json.loads(row["detail"])
    assert detail["sku"] == "SKU-001"
    assert detail["kind"] == "price"
    assert detail["before"]["current_price"] == p.current_price
    assert detail["after"]["current_price"] == applied.after["current_price"]
    raw = row["detail"]
    assert "SKU-001" in raw and "\\u" not in raw  # ensure_ascii=False，中文/明文可读


def test_reject_logs_audit_and_decided_metadata():
    b, p, staged = make()
    rejected = b.reject_change(staged.id, "ops@acme", "毛利不足")
    assert rejected.status == "rejected"
    assert rejected.decided_by == "ops@acme" and rejected.decided_at is not None
    row = b.conn.execute(
        "SELECT actor, detail FROM audit_log WHERE action='rejected'").fetchone()
    assert row["actor"] == "ops@acme"
    detail = json.loads(row["detail"])
    assert detail["sku"] == "SKU-001" and detail["kind"] == "price"
    assert detail["reason"] == "毛利不足"
    # 驳回不写入 "applied"，因此不占用频次护栏配额
    assert b.recent_price_changes("SKU-001") == 0


def test_apply_counts_toward_frequency_guardrail():
    b, _, staged = make()
    assert b.recent_price_changes("SKU-001") == 0
    b.apply_change(staged.id, "ops@acme")
    assert b.recent_price_changes("SKU-001") == 1


def test_reject_after_apply_raises():
    b, _, staged = make()
    b.apply_change(staged.id, "ops@acme")
    with pytest.raises(AlreadyDecided):
        b.reject_change(staged.id, "ops@acme", "改主意了")
    assert b.get_change(staged.id).status == "applied"
    assert b.conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='rejected'").fetchone()[0] == 0


def test_apply_after_reject_raises_and_keeps_price():
    b, p, staged = make()
    b.reject_change(staged.id, "ops@acme", "毛利不足")
    with pytest.raises(AlreadyDecided):
        b.apply_change(staged.id, "ops@acme")
    assert b.get_change(staged.id).status == "rejected"
    assert b.get_product("SKU-001").current_price == p.current_price
    assert b.conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='applied'").fetchone()[0] == 0


def test_reject_twice_raises():
    b, _, staged = make()
    b.reject_change(staged.id, "ops@acme", "毛利不足")
    with pytest.raises(AlreadyDecided):
        b.reject_change(staged.id, "supervisor@acme", "再驳一次")
    assert b.get_change(staged.id).reject_reason == "毛利不足"


def test_reject_unknown_change_raises():
    b = SQLiteMerchantBackend(":memory:")
    with pytest.raises(ChangeNotFound):
        b.reject_change("nope", "ops@acme", "毛利不足")
    assert b.conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0


def test_apply_is_atomic_when_audit_write_fails(monkeypatch):
    b, p, staged = make()

    def boom(*args, **kwargs):
        raise RuntimeError("audit 写失败")

    monkeypatch.setattr(b, "_audit", boom)
    with pytest.raises(RuntimeError):
        b.apply_change(staged.id, "ops@acme")
    # 价格更新与状态更新随审计失败一并回滚
    assert b.get_product("SKU-001").current_price == p.current_price
    assert b.get_change(staged.id).status == "pending"
    assert b.conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0


def test_promo_apply_decides_without_mutating_catalogue():
    b = SQLiteMerchantBackend(":memory:")
    p = b.get_product("SKU-002")
    staged = b.stage_change(ChangeProposal(
        kind="promo", sku="SKU-002", payload={"discount_pct": 15},
        rationale="清库存", evidence=["on_hand=120"]))
    applied = b.apply_change(staged.id, "ops@acme")
    assert b.get_change(staged.id).status == "applied"
    product = b.get_product("SKU-002")
    assert product.current_price == p.current_price and product.status == p.status
    assert applied.before == {"current_price": p.current_price, "status": p.status}
    # 活动生效只落决策、不改商品表：前后值必须相同，不许声称状态已变成 on_sale
    assert applied.after == applied.before
    detail = json.loads(b.conn.execute(
        "SELECT detail FROM audit_log WHERE action='applied'").fetchone()["detail"])
    assert detail["kind"] == "promo" and detail["sku"] == "SKU-002"
    assert detail["before"] == detail["after"]
    # 批的是什么活动记在独立键下，供事后核对
    assert detail["campaign"] == {"discount_pct": 15}
    # promo 生效不占用价格频次配额
    assert b.recent_price_changes("SKU-002") == 0
