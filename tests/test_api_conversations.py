"""会话列表接口：列表、详情回放、删除，以及与 `/chat` 的持久化联动。"""

import json

import httpx
from starlette.requests import Request

from adapters.sqlite.backend import SQLiteMerchantBackend
from api.app import create_app
from api.chat import ChatRequest, chat as chat_endpoint
from tests.fakes import ScriptedLLM


def make_app(llm=None):
    app = create_app(backend=SQLiteMerchantBackend(":memory:"),
                     llm=llm if llm is not None else ScriptedLLM([]))
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    return app, client


def make_request(app) -> Request:
    return Request({"type": "http", "method": "POST", "path": "/chat",
                    "headers": [], "app": app})


async def chat_turn(client, session_id: str, message: str):
    resp = await client.post("/chat", json={"session_id": session_id, "message": message})
    assert resp.status_code == 200
    return resp


async def test_list_is_empty_initially():
    _, client = make_app()
    async with client:
        resp = await client.get("/api/conversations")
    assert resp.status_code == 200
    assert resp.json() == {"items": []}


async def test_chat_turns_become_listable_conversations():
    llm = ScriptedLLM([[{"text": "先看销量"}],
                       [{"tool_calls": [{"id": "t1", "name": "get_stock",
                                         "arguments": {"skus": ["SKU-012"]}}]}],
                       [{"text": "库存 48 件"}],
                       [{"text": "另一段答"}]])
    _, client = make_app(llm)
    async with client:
        await chat_turn(client, "c1", "库存怎么补")
        await chat_turn(client, "c1", "SKU-012 还有多少库存")
        await chat_turn(client, "c2", "你好")

        listed = (await client.get("/api/conversations")).json()["items"]
        assert [item["id"] for item in listed] == ["c2", "c1"]
        assert listed[1]["title"] == "库存怎么补"
        assert listed[1]["message_count"] == 2
        assert listed[1]["updated_at"]

        detail = (await client.get("/api/conversations/c1")).json()
    assert detail["id"] == "c1"
    assert detail["title"] == "库存怎么补"
    assert detail["messages"] == [
        {"role": "user", "text": "库存怎么补"},
        {"role": "assistant", "text": "先看销量", "tools": []},
        {"role": "user", "text": "SKU-012 还有多少库存"},
        {"role": "assistant", "text": "库存 48 件",
         "tools": [{"name": "get_stock", "arguments": {"skus": ["SKU-012"]}}]},
    ]


async def test_unknown_conversation_returns_404():
    _, client = make_app()
    async with client:
        detail = await client.get("/api/conversations/nope")
        deleted = await client.delete("/api/conversations/nope")
    assert detail.status_code == 404
    assert deleted.status_code == 404


async def test_delete_removes_conversation():
    llm = ScriptedLLM([[{"text": "好"}]])
    _, client = make_app(llm)
    async with client:
        await chat_turn(client, "c1", "问一句")
        deleted = await client.delete("/api/conversations/c1")
        assert deleted.status_code == 200
        assert deleted.json() == {"id": "c1", "deleted": True}
        assert (await client.get("/api/conversations")).json() == {"items": []}
        assert (await client.get("/api/conversations/c1")).status_code == 404


async def test_inflight_turn_does_not_resurrect_deleted_conversation():
    """第二轮正在跑时删除会话：该轮收尾补写历史，但不能再把行写回来。"""
    llm = ScriptedLLM([[{"text": "第一答"}],
                       [{"tool_calls": [{"id": "t1", "name": "get_stock",
                                         "arguments": {"skus": ["SKU-012"]}}]}],
                       [{"text": "第二答"}]])
    app, client = make_app(llm)
    async with client:
        await chat_turn(client, "c1", "第一问")

        # 直接驱动第二轮生成器，只取到 tool_call 帧：此时这一轮还没收尾落库
        turn = await chat_endpoint(ChatRequest(session_id="c1", message="第二问"),
                                   make_request(app))
        iterator = turn.body_iterator
        for _ in range(2):
            await iterator.__anext__()

        deleted = await client.delete("/api/conversations/c1")
        assert deleted.status_code == 200
        await iterator.aclose()  # 收尾路径会尝试保存历史

        assert app.state.conversation_store.load("c1") is None
        assert (await client.get("/api/conversations/c1")).status_code == 404
