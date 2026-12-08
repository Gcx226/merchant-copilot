"""`POST /chat`：把 Agent 的事件流原样序列化成 SSE。

帧格式：每个事件一帧 `data: {json}\n\n`，流末尾固定 `data: [DONE]\n\n`
（前端据此判定「本轮真的结束了」，而不是连接意外断掉）。

会话历史按 `session_id` 缓存在 `app.state.sessions`，每轮收尾写回
`conversations` 表：内存缓存丢后（重启/多进程）下一轮从库里恢复，
每个会话一份独立列表，直接交给 Agent 演进——历史只由 Agent 按 OpenAI 契约写入。

两条兜底都在「一轮开始之前」做，且都不碰正在跑的那一轮：

1. 丢弃旧轮（`state.turns`）：客户端硬断开时 Starlette 丢下 body_iterator，
   既不取消也不 aclose（它停在某个 yield 上就此冻结），端点的 finally 不保证执行，
   Agent 的 finally 更不会跑，历史会停在悬空的 assistant(tool_calls) 上。冻结的
   生成器**不是无害的**：它一旦被循环 GC 回收，`aclose()` 会把 Agent 的 finally
   跑起来、补写 interrupted 回复——如果那时 `_repair_history` 已经补过同一份，
   历史里就会出现重复的 tool_call_id（下一条请求直接被模型侧 400）。所以攒着
   每会话当前轮的生成器，下一次开跑前先显式 aclose 掉，把「补写」固定在修复之前。
2. 历史修复（`_repair_history`）：在上面那步之后把仍缺的 tool 回复补齐。
3. 并发保护（`state.busy`）：同会话只允许一轮在跑。不用锁、不打断旧轮，只按
   「开始时间戳 + TTL」拒绝新请求；槽位在端点 finally 里清掉（best effort），
   非运行路径（硬断开、进程内取消）由 TTL 兜底。

槽位**不是全程持有的锁**，只是「这轮刚开始」的时间戳：查戳之后立刻打戳（两步之间
没有 await），随后 `aclose` 旧轮那一步才是挂起点。旧轮若其实仍在跑（生成器正被
别的任务驱动，`aclose` 抛 `RuntimeError`），就打过的新戳留在原地、把它的登记放回去
并直接回 busy 帧——既不修复历史也不开第二轮，避免两条流同时往一份历史里追加。
"""

import json
import time
import uuid
from collections import Counter

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from core.merchant_agent.agent import Agent
from core.merchant_agent.memory import MAX_MEMORIES, render_memory_section

__all__ = ["BUSY_MESSAGE", "BUSY_TTL_SECONDS", "DONE_FRAME", "ChatRequest", "router"]

router = APIRouter()

DONE_FRAME = "data: [DONE]\n\n"

# 一次「一轮没跑完」的最长容忍时长（秒）：超过它就认为槽位是上次硬断开留下的死戳。
# 只看时间戳、不加锁——打戳紧跟在查戳之后，两步之间没有 await。
BUSY_TTL_SECONDS = 120.0
BUSY_MESSAGE = "该会话正在处理中，请等待本轮结束后再发消息"

# 与 Agent 中断补写的措辞保持一致，前端/模型都把这类回复识别成「结果缺失」
_INTERRUPTED_TOOL_CONTENT = {"error": "interrupted",
                             "message": "本轮被中断，工具结果缺失"}

_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    # 关掉反向代理缓冲，逐帧下发才有意义
    "X-Accel-Buffering": "no",
}


class ChatRequest(BaseModel):
    # session_id 可省略：新会话由服务端生成，并通过首个 `session` 事件回传
    session_id: str | None = None
    message: str


def _frame(event: dict) -> str:
    # ensure_ascii=False：中文原样输出，前端无需再解码；
    # default=str：非 JSON 原生值（datetime 等）降级成字符串，绝不因一帧炸掉整条流
    return f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"


def _repair_history(history: list[dict]) -> None:
    """补齐悬空的 tool 回复；纯函数式副作用，幂等，绝不重排或删除已有消息。

    对每条带 `tool_calls` 的 assistant 消息，检查其后紧跟的 `role:"tool"` 块里
    是否每个 id 都有 `tool_call_id` 相同的回复；缺的按调用顺序补在本轮最后一条
    消息之后（若本轮已不在列表尾部，就插在中间——追加到列表末尾会把 tool 回复
    排到后续轮次之后，那本身就是非法历史）。补写内容与 Agent 的中断占位一致。

    id 按**出现次数**配对：同一 id 出现两次调用只回了一条，仍有一次是悬空的，
    用集合去重会把后者误判成已回复、把非法历史留到下一轮。
    """
    i = 0
    while i < len(history):
        message = history[i]
        calls = message.get("tool_calls") if message.get("role") == "assistant" else None
        if not calls:
            i += 1
            continue

        ids = [call.get("id") for call in calls if call.get("id") is not None]
        # 本轮的收尾位置：紧跟其后的那一段 tool 消息（不跨过任何其它角色的消息）
        replied: Counter = Counter()
        end = i + 1
        while end < len(history) and history[end].get("role") == "tool":
            tool_call_id = history[end].get("tool_call_id")
            if tool_call_id in ids:
                replied[tool_call_id] += 1
            end += 1

        missing: list[str] = []
        seen: Counter = Counter()
        for call_id in ids:
            seen[call_id] += 1
            if seen[call_id] > replied[call_id]:
                missing.append(call_id)
        if missing:
            content = json.dumps(_INTERRUPTED_TOOL_CONTENT, ensure_ascii=False)
            history[end:end] = [
                {"role": "tool", "tool_call_id": call_id, "content": content}
                for call_id in missing
            ]
        i = end + len(missing)


def _busy(started_at: float | None) -> bool:
    """槽位仍有效（上一轮还在跑）则为 True；空槽或过期死戳视为空闲。"""
    return started_at is not None and time.monotonic() - started_at < BUSY_TTL_SECONDS


def _reject_busy() -> StreamingResponse:
    """同会话并发：不排队、不打断在跑的那一轮，直接把新请求挡回去。"""

    async def generate():
        yield _frame({"type": "error", "message": BUSY_MESSAGE})
        yield DONE_FRAME

    # 不是「干净收尾」，但仍是完整响应的错误路径：前端能自己区分 error 帧与 turn_complete
    return StreamingResponse(generate(), media_type="text/event-stream",
                             headers=_SSE_HEADERS)


@router.post("/chat")
async def chat(req: ChatRequest, request: Request) -> StreamingResponse:
    state = request.app.state
    session_id = req.session_id or uuid.uuid4().hex

    # 查戳后立刻打戳：两步之间没有 await，不会给同会话的另一个请求留下可乘之机。
    if _busy(state.busy.get(session_id)):
        return _reject_busy()
    started_at = state.busy[session_id] = time.monotonic()

    # 上一轮的生成器可能被硬断开留下（冻结在某个 yield 上）：先关掉它，让 Agent
    # 的 finally 把 interrupted 回复补完，再修复历史——顺序反过来就会补出重复回复。
    # 注意这一步是挂起点，槽位必须先打好（见上）。
    stale = state.turns.pop(session_id, None)
    if stale is not None:
        try:
            await stale[1].aclose()
        except RuntimeError:
            # 旧轮其实还在跑（生成器正被别的任务驱动，只是 TTL 过期了）：不强行打断它。
            # 把登记放回去，并且**不修复历史、不开第二轮**——否则两条流会同时写同一份
            # 历史。刚打的戳留在原地，等 TTL 过期（与硬断开留下的死戳同一条兜底）。
            state.turns[session_id] = stale
            return _reject_busy()

    # 删除过的会话重新提问：墓碑只拦「删除时还在跑的那一轮」，新一轮照常重开
    state.deleted_sessions.discard(session_id)
    store = state.conversation_store
    history = state.sessions.get(session_id)
    if history is None:
        # 内存缓存没有（服务重启/换进程）：从持久化历史恢复，模型才接得上上文
        record = store.load(session_id) if store is not None else None
        history = record["history"] if record is not None else []
        state.sessions[session_id] = history
    # 上一轮可能被硬断开而没补写工具回复：开跑前把历史修成合法的 OpenAI 契约
    _repair_history(history)

    # 每轮现读：本轮 save_memory 写入的条目，下一轮就出现在提示词里
    memories = (state.memory_store.list_active(MAX_MEMORIES)
                if state.memory_store is not None else [])
    agent = Agent(state.backend, state.llm,
                  state.system_prompt + render_memory_section(memories),
                  knowledge=state.knowledge, memory_store=state.memory_store)
    gen = agent.stream_turn(history, req.message)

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
            # 补写完成后再落库：中断轮的 interrupted 占位也一并保存。
            # 删除时的墓碑让残留的那一轮放弃写回，避免复活刚删掉的会话。
            if store is not None and session_id not in state.deleted_sessions:
                store.save(session_id, state.sessions.get(session_id) or [])
            # best effort：只清自己那一轮的槽位，避免误清后来者的戳。
            # 硬断开时 Starlette 不会关这个生成器，finally 不执行——交给 TTL 过期。
            if state.busy.get(session_id) == started_at:
                del state.busy[session_id]
            entry = state.turns.get(session_id)
            # 用开始时间戳认领：万一旧轮的 finally 跑得比新一轮注册还晚，别误删
            if entry is not None and entry[0] == started_at:
                del state.turns[session_id]
        yield DONE_FRAME

    turn = generate()
    # 存下生成器本体，好让下一次开跑前能显式 aclose（见端点开头的 stale 处理）
    state.turns[session_id] = (started_at, turn)
    return StreamingResponse(turn, media_type="text/event-stream",
                             headers=_SSE_HEADERS)
