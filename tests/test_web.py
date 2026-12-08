"""前端产物契约：构建后的 SPA 由 FastAPI 静态挂载在 `/` 提供。

页面本身是 Vue 3 + Element Plus 构建产物（源码在 `frontend/`，`npm run build`
输出到 `web/`）。这里不跑浏览器，只锁定：

1. `/` 返回构建后的入口页，资源全部本地引用且真实可取；
2. 路由表里 API 先于静态挂载注册，`/chat`、`/changes`、`/api/*` 不被吞掉；
3. 未知路径仍是 404（hash 路由不需要服务端 SPA 回退）。
"""

import re

import httpx
import pytest

from adapters.sqlite.backend import SQLiteMerchantBackend
from api.app import create_app
from tests.fakes import ScriptedLLM


def make_client(llm=None):
    app = create_app(backend=SQLiteMerchantBackend(":memory:"),
                     llm=llm if llm is not None else ScriptedLLM([]))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def fetch_index() -> httpx.Response:
    async with make_client() as client:
        return await client.get("/")


async def test_index_is_served():
    r = await fetch_index()
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert '<div id="app">' in r.text
    assert "merchant-copilot" in r.text


async def test_index_assets_are_local_and_loadable():
    body = (await fetch_index()).text
    # 离线 demo：不引外部资源
    for marker in ("cdn.", "http://", "https://"):
        assert marker not in body, marker
    assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', body)
    assert assets, "构建产物必须带本地 JS/CSS 资源"
    async with make_client() as client:
        for path in assets:
            r = await client.get(path)
            assert r.status_code == 200, path


async def test_bundle_wires_chat_approval_and_insight_endpoints():
    body = (await fetch_index()).text
    script = re.search(r'src="(/assets/[^"]+\.js)"', body).group(1)
    async with make_client() as client:
        text = (await client.get(script)).text
    for endpoint in ("/chat", "/changes", "/api/overview", "/api/sales/trend"):
        assert endpoint in text, endpoint
    # RAG：引用事件类型与引用 chip 样式类都必须出现在产物里
    assert "tool_result" in text
    assert "cite-chip" in text
    # 长期记忆：SSE 事件名与记忆页接口都必须出现在产物里
    assert "memory_saved" in text
    assert "/api/memories" in text
    # 会话列表：接口与左侧栏标题都必须出现在产物里
    assert "/api/conversations" in text
    assert "历史会话" in text


async def test_health_endpoint_reports_ok():
    # 本机 IDE/端口探测会轮询 /health，缺了这个路由日志里全是 404
    async with make_client() as client:
        r = await client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


async def test_api_routes_still_work_alongside_static_mount():
    llm = ScriptedLLM([[{"text": "好"}]])
    async with make_client(llm) as client:
        listed = await client.get("/changes", params={"status": "pending"})
        # 静态挂载挂在最外层，但路由表里 API 先注册：/changes 必须仍是 JSON
        assert listed.status_code == 200
        assert "changes" in listed.json()
        assert listed.headers["content-type"].startswith("application/json")

        overview = await client.get("/api/overview")
        assert overview.status_code == 200
        assert "kpis" in overview.json()

        chat = await client.post("/chat", json={"session_id": "s", "message": "hi"})
        assert chat.status_code == 200
        assert chat.headers["content-type"].startswith("text/event-stream")
        assert chat.text.endswith("data: [DONE]\n\n")


async def test_static_mount_does_not_swallow_unknown_paths():
    async with make_client() as client:
        r = await client.get("/no-such-page")
    assert r.status_code == 404
