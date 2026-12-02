"""`POST /chat`：把 Agent 的事件流原样序列化成 SSE。

帧格式：每个事件一帧 `data: {json}\n\n`，流末尾固定 `data: [DONE]\n\n`
（前端据此判定「本轮真的结束了」，而不是连接意外断掉）。

会话历史按 `session_id` 存在 `app.state.sessions`（进程内，本期不持久化），
每个会话一份独立列表，直接交给 Agent 演进——历史只由 Agent 按 OpenAI 契约写入。
"""

import json
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from core.merchant_agent.agent import Agent

__all__ = ["DONE_FRAME", "ChatRequest", "router"]

router = APIRouter()

DONE_FRAME = "data: [DONE]\n\n"


class ChatRequest(BaseModel):
    # session_id 可省略：新会话由服务端生成，并通过首个 `session` 事件回传
    session_id: str | None = None
    message: str


def _frame(event: dict) -> str:
    # ensure_ascii=False：中文原样输出，前端无需再解码；事件本身只含 JSON 原生类型
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


async def _close_abandoned(gen) -> None:
    """关掉被遗弃的事件生成器，让 Agent 的 finally 补齐悬空工具回复。

    若它此刻正在另一轮请求里执行（同会话并发），aclose 会抛 RuntimeError：
    这种情形不能关它，交给它自己的 finally 收尾，本轮照常开始。
    """
    try:
        await gen.aclose()
    except RuntimeError:
        pass


@router.post("/chat")
async def chat(req: ChatRequest, request: Request) -> StreamingResponse:
    state = request.app.state
    session_id = req.session_id or uuid.uuid4().hex
    history = state.sessions.setdefault(session_id, [])

    # 上一轮被遗弃的生成器：客户端硬断开时 Starlette 直接丢掉 body_iterator，
    # 既不取消也不 aclose（它停在某个 yield 上，就此冻结），本端点 generate()
    # 的 finally 因此不保证执行。不显式关掉它，Agent 的补写就永远跑不到，
    # 历史会停在悬空的 assistant(tool_calls) 上，下一轮请求不合法。
    stale = state.inflight.pop(session_id, None)
    if stale is not None:
        await _close_abandoned(stale)

    agent = Agent(state.backend, state.llm, state.system_prompt)
    gen = agent.stream_turn(history, req.message)
    state.inflight[session_id] = gen

    async def generate():
        try:
            # 先报一次会话 id：省略入参的新会话由此拿到自己的身份
            yield _frame({"type": "session", "session_id": session_id})
            async for event in gen:
                yield _frame(event)
        except Exception as e:
            # LLM 流式失败（重试耗尽）等异常绝不能穿出生成器：那会直接掐断连接、
            # 前端只看到空响应。转成 error 事件收尾，历史由 Agent 自己保持可续写。
            yield _frame({"type": "error", "message": f"{type(e).__name__}: {e}"})
        finally:
            # 正常收尾、异常收尾与「调用方主动 aclose」三条路径都走这里：
            # aclose 触发 Agent 的 finally，补齐悬空工具回复，历史才可续写。
            await gen.aclose()
            if state.inflight.get(session_id) is gen:
                del state.inflight[session_id]
        yield DONE_FRAME

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            # 关掉反向代理缓冲，逐帧下发才有意义
            "X-Accel-Buffering": "no",
        },
    )
