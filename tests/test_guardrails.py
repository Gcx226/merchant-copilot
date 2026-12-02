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
    p = PRODUCT.model_copy(update={"current_price": 100.0})
    assert check_guardrails(price_proposal(130.0), p, 0)[0].rule == "max_increase"
    assert check_guardrails(price_proposal(119.0), p, 0) == []


def test_daily_change_cap():
    v = check_guardrails(price_proposal(95.0), PRODUCT, 2)
    assert [x.rule for x in v] == ["max_daily_price_changes"]


def test_promo_budget_cap():
    promo = ChangeProposal(kind="promo", sku="SKU-001", payload={"budget": 6000},
                           rationale="大促", evidence=["e"])
    assert [x.rule for x in check_guardrails(promo, PRODUCT, 0)] == ["max_promo_budget"]


# 计数接口：护栏的 24 小时频次数据源（audit_log 的 detail 由 Task 8 以
# json.dumps(..., ensure_ascii=False) 默认分隔符写入，LIKE 模式须与之对齐）
def _log(backend, action, sku, when):
    backend.conn.execute(
        "INSERT INTO audit_log (change_id, action, actor, detail, created_at)"
        " VALUES (?,?,?,?,?)",
        ("chg-1", action, "ops@acme",
         json.dumps({"sku": sku, "before": {}, "after": {}}, ensure_ascii=False),
         when.isoformat()),
    )
    backend.conn.commit()


def test_recent_price_changes_counts_applied_within_window():
    b = SQLiteMerchantBackend(":memory:")
    now = datetime.now(timezone.utc)
    _log(b, "applied", "SKU-001", now - timedelta(hours=1))
    _log(b, "applied", "SKU-001", now - timedelta(hours=23))
    _log(b, "applied", "SKU-001", now - timedelta(hours=30))   # 窗口外
    _log(b, "applied", "SKU-002", now - timedelta(hours=1))    # 其他 SKU
    _log(b, "rejected", "SKU-001", now - timedelta(hours=1))   # 非 applied

    assert b.recent_price_changes("SKU-001") == 2
    assert b.recent_price_changes("SKU-001", hours=48) == 3
    assert b.recent_price_changes("SKU-999") == 0
