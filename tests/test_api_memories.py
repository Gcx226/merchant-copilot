import httpx

from adapters.sqlite.backend import SQLiteMerchantBackend
from adapters.sqlite.memory_store import SqliteMemoryStore
from api.app import create_app
from tests.fakes import ScriptedLLM


def make_client():
    backend = SQLiteMerchantBackend(":memory:")
    store = SqliteMemoryStore(backend.conn)
    app = create_app(backend=backend, llm=ScriptedLLM([]), memory_store=store)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                               base_url="http://test")
    return client, store


async def test_list_returns_saved_memories_newest_first():
    client, store = make_client()
    store.save("主打户外用品", "fact")
    store.save("不接受到 8 折以下", "constraint")
    async with client:
        r = await client.get("/api/memories")
    assert r.status_code == 200
    items = r.json()["items"]
    assert [m["content"] for m in items] == ["不接受到 8 折以下", "主打户外用品"]
    assert items[0]["category"] == "constraint"
    assert set(items[0]) == {"id", "content", "category", "created_at"}


async def test_limit_out_of_range_is_422():
    client, _ = make_client()
    async with client:
        assert (await client.get("/api/memories?limit=0")).status_code == 422
        assert (await client.get("/api/memories?limit=201")).status_code == 422


async def test_delete_soft_deletes_then_404():
    client, store = make_client()
    memory, _ = store.save("大促前不调价", "constraint")
    async with client:
        r = await client.delete(f"/api/memories/{memory.id}")
        assert r.json() == {"id": memory.id, "deleted": True}
        assert (await client.get("/api/memories")).json()["items"] == []
        again = await client.delete(f"/api/memories/{memory.id}")
    assert again.status_code == 404


async def test_missing_store_degrades_to_empty_list_and_404():
    app = create_app(backend=SQLiteMerchantBackend(":memory:"), llm=ScriptedLLM([]))
    app.state.memory_store = None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        assert (await client.get("/api/memories")).json() == {"items": []}
        assert (await client.delete("/api/memories/nope")).status_code == 404
