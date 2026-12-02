import json
from datetime import datetime, timedelta, timezone

from adapters.sqlite.backend import SQLiteMerchantBackend
from core.merchant_agent.guardrails import check_guardrails
from core.merchant_agent.types import ChangeProposal, Product

PRODUCT = Product(sku="SKU-001", title="帐篷", category="户外", list_price=100.0,
                  current_price=100.0)


def price_proposal(new_price):
    return ChangeProposal(kind="price", sku="SKU-001", payload={"new_price": new_price},
                          rationale="测试", evidence=["e"])


def test_discount_floor():
    v = check_guardrails(price_proposal(60.0), PRODUCT, 0)
    assert [x.rule for x in v] == ["min_discount"]


def test_increase_cap_uses_current_price():
    # 上限必须按 current_price=80 算（96），而不是 list_price=100 的 120：
    # 100 在 list_price 口径下不会触发，只有 current_price 口径才会拦。
    p = PRODUCT.model_copy(update={"list_price": 100.0, "current_price": 80.0})
    assert [x.rule for x in check_guardrails(price_proposal(100.0), p, 0)] == ["max_increase"]
    assert check_guardrails(price_proposal(96.0), p, 0) == []


def test_daily_change_cap():
    v = check_guardrails(price_proposal(95.0), PRODUCT, 2)
    assert [x.rule for x in v] == ["max_daily_price_changes"]


def test_promo_budget_cap():
    promo = ChangeProposal(kind="promo", sku="SKU-001", payload={"budget": 6000},
                           rationale="大促", evidence=["e"])
    assert [x.rule for x in check_guardrails(promo, PRODUCT, 0)] == ["max_promo_budget"]


# 非数值 / 缺失 payload 必须 fail closed（判违规），不能抛异常。
def test_invalid_price_non_numeric_fails_closed():
    assert [x.rule for x in check_guardrails(price_proposal("abc"), PRODUCT, 0)] == [
        "invalid_price"]


def test_invalid_price_negative_fails_closed():
    v = check_guardrails(price_proposal(-1.0), PRODUCT, 0)
    assert [x.rule for x in v] == ["invalid_price"]
    assert "当前 -1.0 元" in v[0].message  # 文案必须带实际值，不只给限制


def test_invalid_price_missing_fails_closed():
    no_price = ChangeProposal(kind="price", sku="SKU-001", payload={},
                              rationale="缺 new_price", evidence=["e"])
    assert [x.rule for x in check_guardrails(no_price, PRODUCT, 0)] == ["invalid_price"]


def test_invalid_budget_non_numeric_fails_closed():
    promo = ChangeProposal(kind="promo", sku="SKU-001", payload={"budget": "abc"},
                           rationale="预算脏数据", evidence=["e"])
    assert [x.rule for x in check_guardrails(promo, PRODUCT, 0)] == ["invalid_budget"]


# NaN / inf 能通过 float()，但与任何数比较恒为 False（`nan <= 0` 为假、
# `inf > 上限` 为真或 `nan > 上限` 为假），因此必须显式要求有限数值。
def test_invalid_price_nan_fails_closed():
    assert [x.rule for x in check_guardrails(price_proposal(float("nan")),
                                             PRODUCT, 0)] == ["invalid_price"]


def test_invalid_price_inf_fails_closed():
    assert [x.rule for x in check_guardrails(price_proposal(float("inf")),
                                             PRODUCT, 0)] == ["invalid_price"]


def test_invalid_budget_nan_fails_closed():
    promo = ChangeProposal(kind="promo", sku="SKU-001", payload={"budget": float("nan")},
                           rationale="预算脏数据", evidence=["e"])
    assert [x.rule for x in check_guardrails(promo, PRODUCT, 0)] == ["invalid_budget"]


def test_invalid_budget_non_numeric_message_has_actual_value():
    promo = ChangeProposal(kind="promo", sku="SKU-001", payload={"budget": "abc"},
                           rationale="预算脏数据", evidence=["e"])
    v = check_guardrails(promo, PRODUCT, 0)
    assert "预算必须为数字" in v[0].message
    assert "'abc'" in v[0].message  # 文案必须带实际值，不只给规则名


# 阈值等号必须放行（>= / <= 语义），避免把边界价误判为违规。
def test_boundaries_are_inclusive():
    p = PRODUCT.model_copy(update={"list_price": 100.0, "current_price": 100.0})
    assert check_guardrails(price_proposal(70.0), p, 0) == []              # 恰好 7 折
    assert check_guardrails(price_proposal(120.0), p, 0) == []             # 恰好 +20%
    promo = ChangeProposal(kind="promo", sku="SKU-001", payload={"budget": 5000},
                           rationale="恰好到顶", evidence=["e"])
    assert check_guardrails(promo, p, 0) == []                             # 恰好 5000 元
    assert check_guardrails(price_proposal(95.0), p, 1) == []              # 已 1 次仍放行


# 计数接口：护栏的 24 小时频次数据源。变更类型与 SKU 以 changes 表为准，
# audit_log 只记录「已生效」动作，两表通过 audit_log.change_id = changes.id 关联。
def _applied(backend, change_id, kind, sku, when, action="applied"):
    stamp = when.isoformat()
    backend.conn.execute(
        "INSERT INTO changes (id, kind, sku, payload, rationale, evidence,"
        " status, created_at, decided_at, decided_by, reject_reason)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (change_id, kind, sku, json.dumps({"new_price": 95.0}), "测试", "[]",
         "applied", stamp, stamp, "ops@acme", None),
    )
    backend.conn.execute(
        "INSERT INTO audit_log (change_id, action, actor, detail, created_at)"
        " VALUES (?,?,?,?,?)",
        (change_id, action, "ops@acme",
         json.dumps({"sku": sku, "before": {}, "after": {}}, ensure_ascii=False),
         stamp),
    )
    backend.conn.commit()


def test_recent_price_changes_counts_applied_within_window():
    b = SQLiteMerchantBackend(":memory:")
    now = datetime.now(timezone.utc)
    _applied(b, "chg-1", "price", "SKU-001", now - timedelta(hours=1))
    _applied(b, "chg-2", "price", "SKU-001", now - timedelta(hours=23))
    _applied(b, "chg-3", "price", "SKU-001", now - timedelta(hours=30))   # 窗口外
    _applied(b, "chg-4", "price", "SKU-002", now - timedelta(hours=1))    # 其他 SKU
    _applied(b, "chg-5", "price", "SKU-001", now - timedelta(hours=1), action="rejected")

    assert b.recent_price_changes("SKU-001") == 2
    assert b.recent_price_changes("SKU-001", hours=48) == 3
    assert b.recent_price_changes("SKU-999") == 0


def test_recent_price_changes_ignores_promo_and_out_of_window():
    b = SQLiteMerchantBackend(":memory:")
    now = datetime.now(timezone.utc)
    _applied(b, "chg-a", "price", "SKU-001", now - timedelta(hours=1))
    _applied(b, "chg-b", "promo", "SKU-001", now - timedelta(hours=1))    # 活动不占价格配额
    _applied(b, "chg-c", "price", "SKU-001", now - timedelta(hours=48))   # 窗口外

    assert b.recent_price_changes("SKU-001") == 1
