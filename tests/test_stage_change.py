import pytest

from adapters.sqlite.backend import SQLiteMerchantBackend
from core.merchant_agent.types import ChangeProposal


def proposal(new_price=99.0):
    return ChangeProposal(kind="price", sku="SKU-001", payload={"new_price": new_price},
                          rationale="库存 62 天", evidence=["on_hand=380", "近30天销量=41"])


def test_stage_creates_pending_without_mutating_product():
    b = SQLiteMerchantBackend(":memory:")
    before = b.get_product("SKU-001").current_price
    staged = b.stage_change(proposal())
    assert staged.status == "pending" and staged.id
    assert b.get_product("SKU-001").current_price == before
    assert b.get_change(staged.id).status == "pending"


def test_list_changes_filters_by_status():
    b = SQLiteMerchantBackend(":memory:")
    b.stage_change(proposal())
    assert len(b.list_changes("pending")) == 1
    assert len(b.list_changes("applied")) == 0


def test_get_change_roundtrips_payload_rationale_and_evidence():
    b = SQLiteMerchantBackend(":memory:")
    staged = b.stage_change(proposal(new_price=42.5))
    loaded = b.get_change(staged.id)
    assert loaded.proposal.payload == {"new_price": 42.5}
    assert loaded.proposal.rationale == "库存 62 天"
    assert loaded.proposal.evidence == ["on_hand=380", "近30天销量=41"]
    assert loaded.proposal.kind == "price" and loaded.proposal.sku == "SKU-001"
    assert loaded.decided_at is None and loaded.decided_by is None
    assert loaded.reject_reason is None
    assert b.get_change("no-such-change") is None


def test_stage_rejects_unknown_sku():
    b = SQLiteMerchantBackend(":memory:")
    with pytest.raises(LookupError):
        b.stage_change(ChangeProposal(kind="price", sku="SKU-999", payload={"new_price": 1.0},
                                      rationale="测试未知 SKU", evidence=["n/a"]))
    assert b.list_changes() == []
