import pytest
from pydantic import ValidationError
from core.merchant_agent.types import ChangeProposal, StagedChange
from datetime import datetime, timezone


def test_proposal_requires_rationale_and_evidence():
    with pytest.raises(ValidationError):
        ChangeProposal(kind="price", sku="SKU-001", payload={"new_price": 99}, rationale="  ", evidence=["x"])
    with pytest.raises(ValidationError):
        ChangeProposal(kind="price", sku="SKU-001", payload={"new_price": 99}, rationale="库存高", evidence=[])


def test_proposal_rejects_unknown_kind():
    with pytest.raises(ValidationError):
        ChangeProposal(kind="coupon", sku="SKU-001", payload={}, rationale="x", evidence=["e"])


def test_staged_change_defaults_to_pending():
    p = ChangeProposal(kind="price", sku="SKU-001", payload={"new_price": 99}, rationale="x", evidence=["e"])
    s = StagedChange(id="c1", proposal=p, created_at=datetime.now(timezone.utc))
    assert s.status == "pending"
