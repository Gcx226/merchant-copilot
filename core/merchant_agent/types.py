from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class Product(BaseModel):
    sku: str
    title: str
    category: str
    list_price: float
    current_price: float
    currency: str = "CNY"
    status: Literal["on_sale", "off_shelf"] = "on_sale"


class StockItem(BaseModel):
    sku: str
    on_hand: int
    reserved: int
    inbound: int
    lead_time_days: int
    updated_at: datetime


class SalesSummary(BaseModel):
    sku: str
    window_days: int
    units_sold: int
    revenue: float
    return_rate: float


class TrendPoint(BaseModel):
    date: str
    units: int
    revenue: float


class SalesTrend(BaseModel):
    sku: str
    points: list[TrendPoint]


class ChangeProposal(BaseModel):
    kind: Literal["price", "promo"]
    sku: str
    payload: dict
    rationale: str
    evidence: list[str] = Field(min_length=1)

    @field_validator("rationale")
    @classmethod
    def rationale_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("rationale 不能为空")
        return v


class StagedChange(BaseModel):
    id: str
    proposal: ChangeProposal
    status: Literal["pending", "approved", "rejected", "applied"] = "pending"
    created_at: datetime
    decided_at: datetime | None = None
    decided_by: str | None = None
    reject_reason: str | None = None


class AppliedChange(BaseModel):
    id: str
    applied_at: datetime
    before: dict
    after: dict
