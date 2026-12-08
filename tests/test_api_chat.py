"""`/chat` SSE 接口：事件流、会话隔离、异常兜底、历史修复与并发保护。

httpx 0.29 的 ASGITransport 会把整个响应体缓冲后一次性返回，传输层无法复现
「客户端中途断开」，因此该场景改为 raw ASGI 驱动（取若干帧后回 `http.disconnect`），
验证断连后遗留的悬空历史会在下一轮开始前被修复成合法的 OpenAI 契约。
"""

import asyncio
import copy
import json
import time

import httpx
import pytest
from starlette.requests import Request

from adapters.sqlite.backend import SQLiteMerchantBackend
from api.app import create_app
from api.chat import (BUSY_MESSAGE, BUSY_TTL_SECONDS, ChatRequest, _repair_history,
                      chat as chat_endpoint)
from tests.fakes import ScriptedLLM

DONE = "data: [DONE]"


def make_client(llm):
    app = create_app(backend=SQLiteMerchantBackend(":memory:"), llm=llm)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def make_app(llm):
    """返回 (app, client)：需要检查 app.state.sessions 的用例用这个。"""
    app = create_app(backend=SQLiteMerchantBackend(":memory:"), llm=llm)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    return app, client


def sse_lines(body: str) -> list[str]:
    return [line for line in body.splitlines() if line.startswith("data: ")]


def sse_events(body: str) -> list[dict]:
    """把 SSE 响应体解析成事件列表（忽略 `data: [DONE]` 终止符）。"""
    return [json.loads(line[len("data: "):]) for line in sse_lines(body) if line != DONE]


def make_request(app) -> Request:
    return Request({"type": "http", "method": "POST", "path": "/chat",
                    "headers": [], "app": app})


async def drive_asgi_until_disconnect(app, session_id: str, message: str,
                                     frames: int) -> None:
    """按真实 ASGI 协议跑一次 `/chat`，发出 frames 帧后宣告断开。

    `send` 里刻意放一个可取消点：真实 uvicorn 的 send 要做 IO，只有在那里让出
    控制权，Starlette 的断连取消才能像生产一样落在 body_iterator 之外
    （这也正是「客户端硬断开后生成器被遗弃」这条路径的来源）。
    """
    body = json.dumps({"session_id": session_id, "message": message}).encode()
    sent: list[dict] = []
    received = {"n": 0}

    async def receive():
        if received["n"] == 0:
            received["n"] = 1
            return {"type": "http.request", "body": body, "more_body": False}
        while len([m for m in sent if m["type"] == "http.response.body"]) < frames:
            await asyncio.sleep(0)
        return {"type": "http.disconnect"}

    async def send(message):
        await asyncio.sleep(0)
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "POST", "path": "/chat", "raw_path": b"/chat", "query_string": b"",
        "root_path": "", "scheme": "http", "server": ("test", 80),
        "client": ("127.0.0.1", 1),
        "headers": [(b"host", b"test"), (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode())],
    }
    await asyncio.wait_for(app(scope, receive, send), timeout=5)
    assert sent[0]["type"] == "http.response.start"
    assert len([m for m in sent if m["type"] == "http.response.body"]) >= frames


def tool_reply_pairing(messages: list[dict]) -> tuple[list[str], list[str]]:
    announced = [c["id"] for m in messages if m.get("tool_calls") for c in m["tool_calls"]]
    replied = [m["tool_call_id"] for m in messages if m["role"] == "tool"]
    return announced, replied


class FlakyLLM:
    """首轮正常回文本，之后的每次流都抛异常：模拟 LLM 侧流式失败。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat(self, messages, tools):
        self.calls += 1
        if self.calls > 1:
            raise RuntimeError("stream boom")
        yield {"text": "好的"}


async def test_chat_streams_sse_events():
    llm = ScriptedLLM([[{"text": "你好"}]])
    async with make_client(llm) as client:
        async with client.stream("POST", "/chat",
                                 json={"session_id": "s1", "message": "hi"}) as resp:
            assert resp.headers["content-type"].startswith("text/event-stream")
            events = [json.loads(line[6:]) async for line in resp.aiter_lines()
                      if line.startswith("data: {")]
    assert events[-1]["type"] == "turn_complete"


async def test_session_history_persists_across_turns():
    llm = ScriptedLLM([[{"text": "一"}], [{"text": "二"}]])
    app = create_app(backend=SQLiteMerchantBackend(":memory:"), llm=llm)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for msg in ("a", "b"):
            async with client.stream("POST", "/chat", json={"session_id": "s", "message": msg}) as r:
                [line async for line in r.aiter_lines()]
    assert len(app.state.sessions["s"]) == 4  # 2 轮 × (user + assistant)


async def test_stream_ends_with_done_sentinel_after_events():
    llm = ScriptedLLM([[{"text": "好"}]])
    async with make_client(llm) as client:
        resp = await client.post("/chat", json={"session_id": "s", "message": "hi"})
    body = resp.text
    assert body.endswith(f"{DONE}\n\n")
    # 每个事件一帧：`data: ...\n\n`
    assert all(line.startswith("data: ") for line in body.splitlines() if line)
    assert sse_lines(body)[-1] == DONE
    assert sse_events(body)[-1] == {"type": "turn_complete", "reason": "end_turn"}


async def test_llm_stream_failure_emits_error_then_done_and_keeps_session_alive():
    app, _ = make_app(FlakyLLM())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post("/chat", json={"session_id": "s", "message": "第一轮"})
        assert sse_events(first.text)[-1] == {"type": "turn_complete", "reason": "end_turn"}

        boom = await client.post("/chat", json={"session_id": "s", "message": "第二轮"})
        # 服务端不崩：仍是 200、仍是完整 SSE 帧、仍以 [DONE] 收尾
        assert boom.status_code == 200
        assert sse_lines(boom.text)[-1] == DONE
        events = sse_events(boom.text)
        errors = [e for e in events if e["type"] == "error"]
        assert len(errors) == 1, events
        assert "stream boom" in errors[0]["message"]
        assert "turn_complete" not in {e["type"] for e in events}

        # 历史：上一轮原样保留，失败轮只留下那条 user 消息（没有伪造的 assistant）
        assert app.state.sessions["s"] == [
            {"role": "user", "content": "第一轮"},
            {"role": "assistant", "content": "好的"},
            {"role": "user", "content": "第二轮"},
        ]

        # 服务仍可继续接单：另一个会话照常走完（仍是错误帧，但连接完整）
        again = await client.post("/chat", json={"session_id": "t", "message": "hi"})
        assert again.status_code == 200
        assert sse_lines(again.text)[-1] == DONE


async def test_tool_turn_streams_tool_call_and_change_proposal():
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "propose_price_change",
                          "arguments": {"sku": "SKU-012", "new_price": 88.0,
                                        "rationale": "库存压货，需拉动动销",
                                        "evidence": ["on_hand=48", "units_sold=12"]}}]}],
        [{"text": "已提交，待审批"}],
    ])
    app, _ = make_app(llm)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/chat", json={"session_id": "p", "message": "给 SKU-012 降价"})

    events = sse_events(resp.text)
    assert [e["type"] for e in events] == [
        "session", "tool_call", "change_proposal", "text_delta", "turn_complete"]

    change = events[2]["change"]
    assert change["status"] == "pending"
    # 提案确实落了库，且事件里带的就是那条 change_id
    assert [c.id for c in app.state.backend.list_changes()] == [change["change_id"]]

    # OpenAI 契约历史：user → assistant(tool_calls) → tool → assistant
    history = app.state.sessions["p"]
    assert [m["role"] for m in history] == ["user", "assistant", "tool", "assistant"]
    assert history[1]["tool_calls"][0]["id"] == "t1"
    assert history[2]["tool_call_id"] == "t1"


async def test_sessions_do_not_share_history():
    llm = ScriptedLLM([[{"text": "一"}], [{"text": "二"}], [{"text": "三"}]])
    app, _ = make_app(llm)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for sid, msg in (("a", "第一"), ("b", "第二"), ("a", "第三")):
            await client.post("/chat", json={"session_id": sid, "message": msg})

    # 第三次请求（会话 a 的第二轮）交给模型的只有 a 的历史
    third = llm.received[2]["messages"]
    assert third[0]["role"] == "system"
    assert [m["content"] for m in third[1:]] == ["第一", "一", "第三"]
    assert set(app.state.sessions) == {"a", "b"}
    assert len(app.state.sessions["a"]) == 4
    assert len(app.state.sessions["b"]) == 2


async def test_session_event_echoes_id_once_and_generates_one_when_missing():
    llm = ScriptedLLM([[{"text": "一"}], [{"text": "二"}]])
    app, _ = make_app(llm)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        known = await client.post("/chat", json={"session_id": "s1", "message": "hi"})
        assert [e for e in sse_events(known.text) if e["type"] == "session"] == [
            {"type": "session", "session_id": "s1"}]

        # session_id 可省略：服务端生成并通过 session 事件回传，历史按它归档
        anon = await client.post("/chat", json={"message": "hi"})
        generated = [e["session_id"] for e in sse_events(anon.text) if e["type"] == "session"]
        assert len(generated) == 1 and generated[0]
        assert generated[0] in app.state.sessions
        assert generated[0] != "s1"


async def test_missing_message_is_rejected():
    llm = ScriptedLLM([[{"text": "一"}]])
    async with make_client(llm) as client:
        resp = await client.post("/chat", json={"session_id": "s"})
    assert resp.status_code == 422


async def test_early_close_still_leaves_paired_tool_replies():
    llm = ScriptedLLM([[
        {"tool_calls": [
            {"id": "t1", "name": "get_stock", "arguments": {"skus": ["SKU-012"]}},
            {"id": "t2", "name": "sales_summary", "arguments": {"sku": "SKU-012"}},
        ]},
    ]])
    app, _ = make_app(llm)
    resp = await chat_endpoint(ChatRequest(session_id="d", message="查库存"), make_request(app))
    iterator = resp.body_iterator

    # 取到第三条 tool_call 帧为止：此时 t1 已执行并落库回复，t2 尚未执行
    frames = [json.loads((await iterator.__anext__())[len("data: "):]) for _ in range(3)]
    assert [f["type"] for f in frames] == ["session", "tool_call", "tool_call"]
    assert [f["name"] for f in frames[1:]] == ["get_stock", "sales_summary"]
    await iterator.aclose()  # 等价于客户端断开后端点关闭生成器

    history = app.state.sessions["d"]
    assert [m["role"] for m in history] == ["user", "assistant", "tool", "tool"]
    # assistant(tool_calls) 的每个 id 都有配对回复：t1 是真实结果，t2 被标为 interrupted
    assert [m["tool_call_id"] for m in history if m["role"] == "tool"] == ["t1", "t2"]
    assert "error" not in json.loads(history[2]["content"])
    assert json.loads(history[3]["content"])["error"] == "interrupted"


@pytest.mark.parametrize("frames", [1, 2])  # 断在第一条/第二条工具调用处：历史必然悬空
async def test_abandoned_stream_is_repaired_before_next_turn(frames):
    """客户端硬断开后，Starlette 丢下 body_iterator、端点 finally 不执行；
    同一会话的下一轮开始前，悬空的工具回复必须被补写成合法历史。"""
    llm = ScriptedLLM([
        [{"tool_calls": [
            {"id": "t1", "name": "get_stock", "arguments": {"skus": ["SKU-012"]}},
            {"id": "t2", "name": "get_stock", "arguments": {"skus": ["SKU-013"]}},
        ]}],
        [{"text": "查完了"}],
    ])
    app, _ = make_app(llm)

    await drive_asgi_until_disconnect(app, session_id="d", message="查库存", frames=frames)

    # 断开当下：assistant(tool_calls) 已落历史，但工具回复还没写全
    announced, replied = tool_reply_pairing(app.state.sessions["d"])
    assert announced == ["t1", "t2"]
    assert set(announced) - set(replied)
    # 端点 finally 没跑，槽位只能靠 TTL 过期——把时间戳拨回 TTL 之外，
    # 模拟「客户端过一会儿回来了」（这正是设计里 TTL 兜的那条非运行路径）。
    assert "d" in app.state.busy
    app.state.busy["d"] -= BUSY_TTL_SECONDS + 1

    # 同一会话的下一轮：开跑前先修复历史，再交给模型
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/chat", json={"session_id": "d", "message": "继续"})
    assert sse_events(resp.text)[-1] == {"type": "turn_complete", "reason": "end_turn"}

    announced, replied = tool_reply_pairing(app.state.sessions["d"])
    assert sorted(announced) == sorted(replied) == ["t1", "t2"]
    # 交给模型的请求里同样是配对的：每个 tool_call_id 都有回复，且回复紧跟本轮 assistant
    sent = llm.received[-1]["messages"]
    sent_announced, sent_replied = tool_reply_pairing(sent)
    assert sorted(sent_announced) == sorted(sent_replied) == ["t1", "t2"]
    assert [m["role"] for m in sent] == [
        "system", "user", "assistant", "tool", "tool", "user"]
    assert [m["tool_call_id"] for m in sent[3:5]] == ["t1", "t2"]
    assert "d" not in app.state.busy  # 正常收尾后槽位已释放


def test_repair_history_fills_gaps_in_place_idempotently():
    """修复的硬性约束：只补不删、不重排、插在「本轮最后一条消息」之后而非列表末尾。"""
    history = [
        {"role": "user", "content": "第一问"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "t1", "type": "function",
             "function": {"name": "get_stock", "arguments": "{}"}},
            {"id": "t2", "type": "function",
             "function": {"name": "get_stock", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "t1", "content": "{\"ok\": true}"},
        {"role": "user", "content": "第二问"},
    ]

    _repair_history(history)

    # t2 插在 t1 之后、第二条 user 之前：追加到列表末尾会排到后续轮次后面，仍非法
    assert [m["role"] for m in history] == ["user", "assistant", "tool", "tool", "user"]
    assert [m.get("tool_call_id") for m in history[2:4]] == ["t1", "t2"]
    assert json.loads(history[2]["content"]) == {"ok": True}  # 已有回复原样不动
    assert json.loads(history[3]["content"]) == {
        "error": "interrupted", "message": "本轮被中断，工具结果缺失"}

    snapshot = copy.deepcopy(history)
    _repair_history(history)  # 幂等：合法历史不再变化
    assert history == snapshot


def test_repair_history_pairs_duplicate_ids_by_occurrence():
    """同 id 的两次调用只回了一条：仍有一次是悬空的，集合去重会把它漏掉。"""
    history = [
        {"role": "user", "content": "第一问"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "dup", "type": "function",
             "function": {"name": "get_stock", "arguments": "{\"skus\": [\"SKU-001\"]}"}},
            {"id": "dup", "type": "function",
             "function": {"name": "get_stock", "arguments": "{\"skus\": [\"SKU-002\"]}"}},
        ]},
        {"role": "tool", "tool_call_id": "dup", "content": "{\"ok\": true}"},
        {"role": "user", "content": "第二问"},
    ]

    _repair_history(history)

    # 只补第二条：位置仍在本轮 tool 块内、第二条 user 之前
    assert [m["role"] for m in history] == ["user", "assistant", "tool", "tool", "user"]
    assert [m.get("tool_call_id") for m in history[2:4]] == ["dup", "dup"]
    assert json.loads(history[2]["content"]) == {"ok": True}  # 已有的真实回复不被覆盖
    assert json.loads(history[3]["content"]) == {
        "error": "interrupted", "message": "本轮被中断，工具结果缺失"}

    snapshot = copy.deepcopy(history)
    _repair_history(history)  # 幂等：两条调用都已配对，不再补第三份
    assert history == snapshot


async def test_busy_session_rejects_second_turn_with_error_then_done():
    """同会话并发：槽位是新鲜的（< TTL）就拒掉新请求，不打断、不排队、不调用模型。"""
    llm = ScriptedLLM([[{"text": "不该被调用"}]])
    app, _ = make_app(llm)
    app.state.busy["s"] = time.monotonic()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/chat", json={"session_id": "s", "message": "hi"})

    assert resp.status_code == 200
    assert sse_lines(resp.text) == [
        f'data: {json.dumps({"type": "error", "message": BUSY_MESSAGE}, ensure_ascii=False)}',
        DONE,
    ]
    assert llm.calls == 0                       # 没有为被拒的请求开跑
    assert "s" not in app.state.sessions        # 连历史都不建
    assert "s" in app.state.busy                # 也不误清正在跑那一轮的槽位


async def test_stale_busy_stamp_is_accepted_and_overwritten():
    """死戳（> TTL，通常是硬断开留下的）视为空闲：照常开跑并覆盖新时间戳。"""
    llm = ScriptedLLM([[{"text": "好"}]])
    app, _ = make_app(llm)
    app.state.busy["s"] = time.monotonic() - (BUSY_TTL_SECONDS + 1)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/chat", json={"session_id": "s", "message": "hi"})

    assert sse_events(resp.text)[-1] == {"type": "turn_complete", "reason": "end_turn"}
    assert app.state.sessions["s"][-1] == {"role": "assistant", "content": "好"}
    assert "s" not in app.state.busy             # 覆盖旧戳后在本轮收尾时清空


async def test_normal_turn_clears_busy_slot():
    """正常一轮结束后槽位必须清空，否则同会话的第二轮会被自己的死戳挡住。"""
    llm = ScriptedLLM([[{"text": "一"}], [{"text": "二"}]])
    app, _ = make_app(llm)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post("/chat", json={"session_id": "s", "message": "a"})
        assert app.state.busy == {}
        second = await client.post("/chat", json={"session_id": "s", "message": "b"})

    assert sse_events(first.text)[-1]["type"] == "turn_complete"
    assert sse_events(second.text)[-1]["type"] == "turn_complete"
    assert app.state.busy == {}
    assert len(app.state.sessions["s"]) == 4


class _RunningTurn:
    """仍被别的任务驱动着的旧轮替身：`aclose()` 抛 RuntimeError。

    async generator 对象不允许挂属性，没法直接替换它的 `aclose`，故用鸭子类型
    替身模拟「生成器正在运行」——CPython 对这种情况正是抛 RuntimeError。
    """

    def __init__(self):
        self.aclose_calls = 0

    async def aclose(self):
        self.aclose_calls += 1
        raise RuntimeError("aclose(): asynchronous generator is already running")


async def test_running_stale_turn_yields_busy_frame_and_leaves_history_alone():
    """旧轮其实还在跑：不修历史、不开第二轮，直接回 busy 帧（并发保护的窄窗口）。"""
    llm = ScriptedLLM([[{"text": "不该被调用"}]])
    app, _ = make_app(llm)
    stale = (time.monotonic() - (BUSY_TTL_SECONDS + 1), _RunningTurn())
    app.state.turns["s"] = stale
    app.state.sessions["s"] = [
        {"role": "user", "content": "查库存"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "t1", "type": "function",
             "function": {"name": "get_stock", "arguments": "{}"}}]},
    ]
    snapshot = copy.deepcopy(app.state.sessions["s"])

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/chat", json={"session_id": "s", "message": "继续"})

    assert resp.status_code == 200
    assert sse_lines(resp.text) == [
        f'data: {json.dumps({"type": "error", "message": BUSY_MESSAGE}, ensure_ascii=False)}',
        DONE,
    ]
    assert llm.calls == 0                            # 没有开第二轮，也没有去修历史
    assert stale[1].aclose_calls == 1                # 只试过这一次，没有重试
    assert app.state.sessions["s"] == snapshot       # 悬空历史原样保留（没补 interrupted）
    assert app.state.turns["s"] is stale             # 登记放回去了，等它自己收尾
    assert "s" in app.state.busy                     # 新戳留在原地，TTL 兜底


async def test_stale_turn_is_closed_before_repair_so_placeholder_appears_once():
    """旧轮在修复之前被 aclose：interrupted 占位由旧轮补一次，修复层不再补第二份。"""
    llm = ScriptedLLM([
        [{"tool_calls": [
            {"id": "t1", "name": "get_stock", "arguments": {"skus": ["SKU-012"]}},
            {"id": "t2", "name": "get_stock", "arguments": {"skus": ["SKU-013"]}},
        ]}],
        [{"text": "查完了"}],
    ])
    app, _ = make_app(llm)

    # 第一轮只取到「session + 第一条 tool_call」就撒手：生成器冻结着、留在 state.turns
    first = await chat_endpoint(ChatRequest(session_id="d", message="查库存"), make_request(app))
    iterator = first.body_iterator
    for _ in range(2):
        await iterator.__anext__()
    assert "d" in app.state.turns                    # 没 aclose：正是被遗弃的那一轮
    assert [m["role"] for m in app.state.sessions["d"]] == ["user", "assistant"]

    # 过一会儿回来了：TTL 已过，旧轮在修复之前先被 aclose，由它补写 interrupted
    app.state.busy["d"] -= BUSY_TTL_SECONDS + 1
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/chat", json={"session_id": "d", "message": "继续"})
    assert sse_events(resp.text)[-1] == {"type": "turn_complete", "reason": "end_turn"}

    history = app.state.sessions["d"]
    replies = [m for m in history if m["role"] == "tool"]
    # 每个 tool_call_id 恰好一条回复：关闭旧轮补一次 + 修复层看到已补齐、不再补
    assert [m["tool_call_id"] for m in replies] == ["t1", "t2"]
    assert all(json.loads(m["content"])["error"] == "interrupted" for m in replies)


async def test_chat_streams_tool_result_for_policy_search():
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "search_policy",
                          "arguments": {"query": "价格保护期"}}]}],
        [{"text": "价格保护期为 15 天"}],
    ])
    app, client = make_app(llm)
    async with client:
        resp = await client.post("/chat", json={"session_id": "k", "message": "价格保护期多久"})

    events = sse_events(resp.text)
    assert [e["type"] for e in events] == [
        "session", "tool_call", "tool_result", "text_delta", "turn_complete"]
    # 真实语料下 top_k=3 会命中同文档的多节：事件只带标题、条数与工具结果一致，
    # 且最相关的那条排在首位（spec 的检索顺序即引用顺序）。
    citations = events[2]["citations"]
    assert events[2]["type"] == "tool_result" and events[2]["name"] == "search_policy"
    assert citations[0] == {"doc": "价格保护", "section": "保护期"}
    history = app.state.sessions["k"]
    assert [m["role"] for m in history] == ["user", "assistant", "tool", "assistant"]
    tool_msg = [m for m in history if m["role"] == "tool"][0]
    passages = json.loads(tool_msg["content"])["passages"]
    assert citations == [{"doc": p["doc"], "section": p["section"]} for p in passages]


async def test_create_app_wires_injected_dependencies():
    from pathlib import Path

    from core.merchant_agent.knowledge import KnowledgeIndex

    llm = ScriptedLLM([])
    backend = SQLiteMerchantBackend(":memory:")
    knowledge = KnowledgeIndex.build(Path(__file__).parent.parent / "knowledge")
    app = create_app(backend=backend, llm=llm, knowledge=knowledge)
    assert app.state.backend is backend
    assert app.state.llm is llm
    assert app.state.knowledge is knowledge
    assert "不得虚构" in app.state.system_prompt
    assert app.state.sessions == {}
    assert app.state.busy == {}


async def test_create_app_derives_memory_store_from_sqlite_backend():
    app = create_app(backend=SQLiteMerchantBackend(":memory:"), llm=ScriptedLLM([]))
    assert app.state.memory_store is not None
    assert app.state.memory_store.list_active() == []


async def test_create_app_derives_conversation_store_from_sqlite_backend():
    app = create_app(backend=SQLiteMerchantBackend(":memory:"), llm=ScriptedLLM([]))
    assert app.state.conversation_store is not None
    assert app.state.conversation_store.list_summaries() == []


async def test_history_survives_restart_via_conversation_store():
    """进程内存清空（等价于重启服务）后，同一 session_id 的下一轮仍带完整历史。"""
    llm = ScriptedLLM([[{"text": "一"}], [{"text": "二"}]])
    app, client = make_app(llm)
    async with client:
        await client.post("/chat", json={"session_id": "s", "message": "第一问"})
        app.state.sessions.clear()  # 重启：内存缓存没了，只剩库里那份
        await client.post("/chat", json={"session_id": "s", "message": "第二问"})

    second = llm.received[1]["messages"]
    assert [m["content"] for m in second[1:]] == ["第一问", "一", "第二问"]
    stored = app.state.conversation_store.load("s")["history"]
    assert [m["role"] for m in stored] == ["user", "assistant", "user", "assistant"]



async def test_chat_injects_memories_per_turn():
    llm = ScriptedLLM([[{"text": "好的"}]])
    app = create_app(backend=SQLiteMerchantBackend(":memory:"), llm=llm)
    app.state.memory_store.save("不接受到 8 折以下", "constraint")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        r = await client.post("/chat", json={"message": "你好"})
        assert r.status_code == 200
    system = llm.received[0]["messages"][0]
    assert system["role"] == "system"
    assert "## 商家长期记忆" in system["content"]
    assert "[约束] 不接受到 8 折以下" in system["content"]


async def test_memory_saved_this_turn_is_injected_next_turn():
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "save_memory",
                          "arguments": {"content": "我们店主打户外用品",
                                        "category": "fact"}}]}],
        [{"text": "记住了"}],
        [{"text": "记得"}],
    ])
    app = create_app(backend=SQLiteMerchantBackend(":memory:"), llm=llm)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        first = await client.post("/chat", json={"message": "我们店主打户外用品"})
        assert first.status_code == 200
        session = app.state.sessions and next(iter(app.state.sessions))
        second = await client.post("/chat",
                                   json={"message": "你记得我店定位吗", "session_id": session})
        assert second.status_code == 200
    # 第二轮第一次模型调用的 system 提示词里必须已有刚写入的记忆
    assert "我们店主打户外用品" in llm.received[2]["messages"][0]["content"]
    # 上面那句会被提示词的示例句误满足（规则 9 就举了同一个例子），故再钉渲染行：
    # 只有真的把库里那条记忆渲染进提示词，才会带类别标签前缀
    assert "- [事实] 我们店主打户外用品" in llm.received[2]["messages"][0]["content"]
