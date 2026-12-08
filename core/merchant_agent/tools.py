"""工具契约层：模型可见的工具注册表、JSON Schema 与统一调度入口。

安全契约是结构性的：只有 6 个只读工具、2 个「暂存提案」工具与 1 个记忆写入工具进入注册表，
`apply_change` / `reject_change` 等写生效能力不存在于本模块，
模型没有任何调用途径。任何执行失败（参数非法、找不到、未知工具、内部异常）
都以结构化错误 dict 返回给模型，绝不向外抛异常打断整轮对话。
"""

import json
from dataclasses import dataclass
from typing import Callable, Literal

from pydantic import BaseModel, Field, ValidationError

from .backend import MerchantBackend
from .knowledge import MAX_PASSAGE_CHARS, KnowledgeIndex
from .memory import MemoryStore
from .types import ChangeProposal, StockItem

__all__ = ["TOOLS", "TOOL_SCHEMAS", "ToolSpec", "dispatch_tool"]


class ListProductsArgs(BaseModel):
    query: str = ""
    limit: int = Field(default=10, ge=1, le=50)


class GetStockArgs(BaseModel):
    skus: list[str] = Field(min_length=1, max_length=20)


class SalesArgs(BaseModel):
    sku: str
    window_days: int = Field(default=30, ge=1, le=90)


class PriceChangeArgs(BaseModel):
    sku: str
    # allow_inf_nan=False：inf/nan 在工具边界就被判为 invalid_argument
    new_price: float = Field(gt=0, allow_inf_nan=False)
    # min_length=1 + \S：空白字符串与空串都不算给了理由
    rationale: str = Field(min_length=1, pattern=r"\S")
    evidence: list[str] = Field(min_length=1)


class PromoArgs(BaseModel):
    sku: str
    budget: float = Field(gt=0, allow_inf_nan=False)
    duration_days: int = Field(default=3, ge=1, le=30)
    rationale: str = Field(min_length=1, pattern=r"\S")
    evidence: list[str] = Field(min_length=1)


class SearchPolicyArgs(BaseModel):
    query: str = Field(min_length=1, pattern=r"\S")
    top_k: int = Field(default=3, ge=1, le=5)


class SaveMemoryArgs(BaseModel):
    content: str = Field(min_length=4, max_length=200, pattern=r"\S")
    category: Literal["preference", "fact", "constraint"] = "fact"


@dataclass
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable


def _field_path(loc: tuple) -> str | None:
    return ".".join(str(p) for p in loc) if loc else None


def _invalid_argument(e: ValidationError) -> dict:
    """Pydantic 校验失败的统一出口：args 校验与提案模型构造共用同一 shape。"""
    errors = e.errors()
    details = "；".join(
        f"{_field_path(err['loc']) or '<root>'}: {err['msg']}" for err in errors)
    return {"error": "invalid_argument", "field": _field_path(errors[0]["loc"]),
            "message": f"参数校验失败：{details}"}


def _list_products(a: ListProductsArgs, b: MerchantBackend) -> dict:
    return {"items": [p.model_dump() for p in b.list_products(a.query, a.limit)]}


def _get_stock(a: GetStockArgs, b: MerchantBackend) -> dict:
    """按请求的 SKU 顺序回填库存；不依赖后端行序，未知 SKU 单独列在 missing。"""
    found: dict[str, StockItem] = {}
    for item in b.get_stock(a.skus):
        found.setdefault(item.sku, item)
    items: list[dict] = []
    missing: list[str] = []
    seen: set[str] = set()
    for sku in a.skus:
        if sku in seen:
            continue
        seen.add(sku)
        item = found.get(sku)
        if item is None:
            missing.append(sku)
        else:
            items.append(item.model_dump(mode="json"))
    return {"items": items, "missing": missing}


def _sales_summary(a: SalesArgs, b: MerchantBackend) -> dict:
    return {"summary": b.sales_summary(a.sku, a.window_days).model_dump()}


def _sales_trend(a: SalesArgs, b: MerchantBackend) -> dict:
    return {"trend": b.sales_trend(a.sku, a.window_days).model_dump()}


def _search_policy(a: SearchPolicyArgs, b: MerchantBackend,
                   knowledge: KnowledgeIndex) -> dict:
    passages = knowledge.search(a.query, a.top_k)
    return {"query": a.query, "passages": [
        {"doc": p.doc, "section": p.section,
         "text": p.text if len(p.text) <= MAX_PASSAGE_CHARS
         else p.text[:MAX_PASSAGE_CHARS] + "…",
         "score": p.score}
        for p in passages]}


def _save_memory(a: SaveMemoryArgs, store: MemoryStore) -> dict:
    memory, duplicate = store.save(a.content, a.category)
    return {"id": memory.id, "content": memory.content,
            "category": memory.category, "duplicate": duplicate}


def _propose_price_change(a: PriceChangeArgs, b: MerchantBackend) -> dict:
    product = b.get_product(a.sku)
    if product is None:
        raise LookupError(f"SKU 不存在: {a.sku}")
    try:
        proposal = ChangeProposal(
            kind="price", sku=a.sku, payload={"new_price": a.new_price},
            rationale=a.rationale, evidence=a.evidence)
    except ValidationError as e:
        # 提案模型若进一步收紧（如 rationale 非空白），也归到 invalid_argument
        return _invalid_argument(e)
    staged = b.stage_change(proposal)
    pct = (a.new_price - product.current_price) / product.current_price * 100
    # 除 summary 外回传结构化提案字段：SSE 的 change_proposal 帧直接透传本结果，
    # 前端据此渲染提案类型与理由（change_id 单独查询也可，但少一次往返）。
    return {"change_id": staged.id, "status": "pending", "kind": "price",
            "sku": a.sku, "payload": proposal.payload,
            "rationale": a.rationale, "evidence": a.evidence,
            "summary": f"{a.sku} 价格由 {product.current_price} 调整为 {a.new_price}"
                       f"（{pct:+.1f}%），理由：{a.rationale}。该变更待人工审批，未生效。"}


def _propose_promo_campaign(a: PromoArgs, b: MerchantBackend) -> dict:
    try:
        proposal = ChangeProposal(
            kind="promo", sku=a.sku,
            payload={"budget": a.budget, "duration_days": a.duration_days},
            rationale=a.rationale, evidence=a.evidence)
    except ValidationError as e:
        return _invalid_argument(e)
    staged = b.stage_change(proposal)
    return {"change_id": staged.id, "status": "pending", "kind": "promo",
            "sku": a.sku, "payload": proposal.payload,
            "rationale": a.rationale, "evidence": a.evidence,
            "summary": f"{a.sku} 促销方案：预算 {a.budget} 元、持续 {a.duration_days} 天，"
                       f"理由：{a.rationale}。该变更待人工审批，未生效。"}


TOOLS: dict[str, ToolSpec] = {s.name: s for s in [
    ToolSpec("list_products", "按关键词或 SKU 搜索商品，返回标题、标价、当前价。", ListProductsArgs, _list_products),
    ToolSpec("get_stock", "批量查询库存：现货、锁定、在途、补货周期。", GetStockArgs, _get_stock),
    ToolSpec("sales_summary", "查询某 SKU 在窗口期内的销量、销售额、退货率。", SalesArgs, _sales_summary),
    ToolSpec("sales_trend", "查询某 SKU 的逐日销量趋势。", SalesArgs, _sales_trend),
    ToolSpec("propose_price_change", "提交调价提案（不生效，需人工审批）。必须给出理由与数据证据。", PriceChangeArgs, _propose_price_change),
    ToolSpec("propose_promo_campaign", "提交促销活动提案（不生效，需人工审批）。必须给出理由与数据证据。", PromoArgs, _propose_promo_campaign),
    ToolSpec("search_policy", "检索平台规则与政策知识库（价格保护、退换货、大促报名、违规处罚、发票）。涉及规则/政策的问题必须先查再答，并在回答中标注出处。", SearchPolicyArgs, _search_policy),
    ToolSpec("save_memory", "记录跨会话仍成立的商家偏好、事实或约束；一次性任务指令不记录。", SaveMemoryArgs, _save_memory),
]}

TOOL_SCHEMAS = [
    {"type": "function", "function": {"name": s.name, "description": s.description,
                                      "parameters": s.args_model.model_json_schema()}}
    for s in TOOLS.values()
]


def dispatch_tool(name: str, args: dict | str, backend: MerchantBackend,
                  knowledge: KnowledgeIndex | None = None,
                  memory_store: MemoryStore | None = None) -> dict:
    """校验参数并执行工具；所有失败都转成结构化错误，不向外抛异常。"""
    spec = TOOLS.get(name)
    if spec is None:
        return {"error": "unknown_tool", "message": f"未知工具，可用：{sorted(TOOLS)}"}
    if isinstance(args, str):
        # 模型常把 function.arguments 直接给成字符串（spec §13）：先宽松解析。
        # json.loads 对 str 输入可能抛：JSONDecodeError（解析失败，是 ValueError 的子类）、
        # ValueError（超长整数字面量触发 int-string digit 上限）、RecursionError（嵌套过深）。
        # 三者都要吞掉，才守得住「绝不抛异常」的契约。
        try:
            args = json.loads(args)
        except (ValueError, RecursionError):
            return {"error": "invalid_argument", "field": "arguments",
                    "message": "参数不是合法 JSON"}
    try:
        parsed = spec.args_model.model_validate(args)
    except ValidationError as e:
        return _invalid_argument(e)
    try:
        if name == "search_policy":
            if knowledge is None:
                return {"error": "tool_failed", "message": "知识库未初始化"}
            return spec.handler(parsed, backend, knowledge)
        if name == "save_memory":
            if memory_store is None:
                return {"error": "tool_failed", "message": "记忆未初始化"}
            return spec.handler(parsed, memory_store)
        return spec.handler(parsed, backend)
    except LookupError as e:
        return {"error": "not_found", "message": str(e)}
    except Exception as e:  # 工具内部异常回灌给模型，不中断整轮
        return {"error": "tool_failed", "message": f"{type(e).__name__}: {e}"}
