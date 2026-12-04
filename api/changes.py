"""审批接口：列表、通过、驳回。

这是整个系统里**唯一**能触发 `apply_change` 的 HTTP 路径——工具注册表只暴露
`stage_change`，模型无法自行生效任何变更。通过路径严格按顺序执行：

1. 取变更，必须是 `pending`（未知 → 404，已决策 → `already_decided`）；
2. 取该 SKU 的**当前**商品状态（缺失 → 404）；
3. 用当前状态 + 近 24 小时价格变更次数评估护栏，有违规即 409 返回全部违规，
   **不调用** `apply_change`（fail closed：拦不住就不放行）；
4. 无违规则生效，返回 applied 审计前后值。

第 3 步刻意读审批时刻的商品状态而非暂存时刻：暂存到审批之间商品可能已被
改价，按旧状态放行等于让这条变更绕过护栏。

审批人只从请求体 `approver` 取，绝不信任请求头/cookie。

**三个 handler 都是 `async def`，不在里面 await 任何东西**：后端与 `/chat`
共用同一条 SQLite 连接，而 `def`（同步）handler 会被 FastAPI 丢进线程池执行——
那就变成多线程并发访问同一条连接（`check_same_thread=False` 只是关掉了检查，
不是让它变安全）。写成 `async def` 让全部 SQLite 访问留在事件循环线程上，
与 `/chat` 天然串行。handler 体内的同步调用都是纯内存/SQLite 局部操作，不阻塞。
"""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from core.merchant_agent.errors import AlreadyDecided, ChangeNotFound
from core.merchant_agent.guardrails import check_guardrails

__all__ = ["ApproveRequest", "RejectRequest", "router"]

router = APIRouter()


class _DeciderBody(BaseModel):
    """需要审批人身份的请求体基类：approver 必填且不能是空白串。"""

    approver: str = Field(min_length=1)

    @field_validator("approver")
    @classmethod
    def approver_not_blank(cls, v: str) -> str:
        # 记录进审计的操作人不能是 " "——那样等于匿名放行
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("approver 不能为空")
        return cleaned


class ApproveRequest(_DeciderBody):
    pass


class RejectRequest(_DeciderBody):
    reason: str


def _serialize(change) -> dict:
    """列表/详情共用的变更视图：提案字段 + 决策元数据，够后台页渲染即可。"""
    return {
        "id": change.id,
        "status": change.status,
        "kind": change.proposal.kind,
        "sku": change.proposal.sku,
        "payload": change.proposal.payload,
        "rationale": change.proposal.rationale,
        "evidence": change.proposal.evidence,
        "created_at": str(change.created_at),
        "decided_at": str(change.decided_at) if change.decided_at else None,
        "decided_by": change.decided_by,
        "reject_reason": change.reject_reason,
    }


@router.get("/changes")
async def list_changes(request: Request, status: str | None = None):
    """按状态筛选变更（不传则全部），按创建时间倒序。"""
    changes = request.app.state.backend.list_changes(status)
    return {"changes": [_serialize(c) for c in changes]}


@router.post("/changes/{change_id}/approve")
async def approve(change_id: str, body: ApproveRequest, request: Request):
    backend = request.app.state.backend
    change = backend.get_change(change_id)
    if change is None:
        raise HTTPException(status_code=404, detail="变更不存在")
    if change.status != "pending":
        # 已决策是正常竞态，不是错误：幂等地告诉调用方当前状态即可
        return {"result": "already_decided", "status": change.status}

    product = backend.get_product(change.proposal.sku)
    if product is None:
        raise HTTPException(status_code=404, detail="SKU 不存在")

    violations = check_guardrails(change.proposal, product,
                                  backend.recent_price_changes(change.proposal.sku, 24))
    if violations:
        payload = [v.model_dump() for v in violations]
        # 拦下也要留痕（spec §9：拒绝需写入 audit_log，不静默失败）：变更保持
        # pending，但这次违规提案与违规清单必须可追溯，否则没人知道模型试过什么。
        backend.record_guardrail_block(change_id, body.approver, payload)
        # 一次性返回全部违规，前端无须重试才能看全；此处绝不落 apply_change
        return JSONResponse(status_code=409, content={
            "result": "guardrail_rejected",
            "violations": payload})

    try:
        applied = backend.apply_change(change_id, body.approver)
    except AlreadyDecided as e:
        # 护栏评估与生效之间被别的请求抢先决策：按冲突返回，不重试
        raise HTTPException(status_code=409, detail=str(e))
    return {"result": "applied", "change": applied.model_dump(mode="json")}


@router.post("/changes/{change_id}/reject")
async def reject(change_id: str, body: RejectRequest, request: Request):
    backend = request.app.state.backend
    try:
        change = backend.reject_change(change_id, body.approver, body.reason)
    except ChangeNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    except AlreadyDecided:
        # 异常不携带状态，回查一次换取真实状态（已 applied / rejected）
        current = backend.get_change(change_id)
        return {"result": "already_decided",
                "status": current.status if current else "unknown"}
    return {"result": "rejected", "change": _serialize(change)}
