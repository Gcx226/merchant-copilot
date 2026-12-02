"""审批护栏：纯代码规则，在审批（生效）前逐条校验提案。

模型无法通过说服绕过这些规则——它们只看提案、商品与近期变更次数，
不读自然语言，也不做任何数据库访问（近期次数由调用方查好后传入）。
"""

import math

from pydantic import BaseModel

from .types import ChangeProposal, Product

MIN_DISCOUNT_RATIO = 0.7
MAX_INCREASE_RATIO = 0.20
MAX_DAILY_PRICE_CHANGES = 2
MAX_PROMO_BUDGET = 5000.0


class Violation(BaseModel):
    rule: str
    message: str
    limit: float | int | None = None
    actual: float | int | None = None


def check_guardrails(proposal: ChangeProposal, product: Product,
                     recent_price_changes_24h: int) -> list[Violation]:
    """返回全部命中的违规；空列表表示可以放行。"""
    out: list[Violation] = []
    if proposal.kind == "price":
        raw_price = proposal.payload.get("new_price", 0)
        try:
            new_price = float(raw_price)
        except (TypeError, ValueError):
            # 非数字 payload 一律判违规（fail closed），不抛异常
            out.append(Violation(
                rule="invalid_price",
                message=f"新价格必须为正数，当前 {raw_price} 元"))
            return out
        if not math.isfinite(new_price):
            # NaN/inf 能通过 float()，且与任何数比较恒为 False，会绕过全部阈值校验
            out.append(Violation(
                rule="invalid_price",
                message=f"新价格必须为有限数值，当前 {new_price} 元"))
            return out
        if new_price <= 0:
            out.append(Violation(
                rule="invalid_price",
                message=f"新价格必须为正数，当前 {new_price} 元"))
            return out
        floor = product.list_price * MIN_DISCOUNT_RATIO
        if new_price < floor:
            out.append(Violation(
                rule="min_discount",
                message=f"折扣低于 {MIN_DISCOUNT_RATIO:.0%}（最低 {floor:.2f} 元），"
                        f"当前 {new_price:.2f} 元",
                limit=round(floor, 2), actual=new_price))
        ceiling = product.current_price * (1 + MAX_INCREASE_RATIO)
        if product.current_price and new_price > ceiling:
            out.append(Violation(
                rule="max_increase",
                message=f"单次涨幅超过 {MAX_INCREASE_RATIO:.0%}（上限 {ceiling:.2f} 元），"
                        f"当前 {new_price:.2f} 元",
                limit=round(ceiling, 2), actual=new_price))
        if recent_price_changes_24h >= MAX_DAILY_PRICE_CHANGES:
            out.append(Violation(
                rule="max_daily_price_changes",
                message=f"24 小时内价格变更已达上限 {MAX_DAILY_PRICE_CHANGES} 次，"
                        f"当前 {recent_price_changes_24h} 次",
                limit=MAX_DAILY_PRICE_CHANGES, actual=recent_price_changes_24h))
    elif proposal.kind == "promo":
        raw = proposal.payload.get("budget", 0)
        try:
            budget = float(raw)
        except (TypeError, ValueError):
            # 非数字预算同样 fail closed：判违规并跳过预算比较
            out.append(Violation(rule="invalid_budget",
                                 message=f"预算必须为数字，当前 {raw!r}"))
        else:
            if not math.isfinite(budget):
                # 同上：NaN/inf 无法被 "> 上限" 拦住
                out.append(Violation(rule="invalid_budget",
                                     message=f"预算必须为有限数值，当前 {budget}"))
            elif budget > MAX_PROMO_BUDGET:
                out.append(Violation(
                    rule="max_promo_budget",
                    message=f"活动预算超过上限 {MAX_PROMO_BUDGET:.0f} 元，"
                            f"当前 {budget:.0f} 元",
                    limit=MAX_PROMO_BUDGET, actual=budget))
    return out
