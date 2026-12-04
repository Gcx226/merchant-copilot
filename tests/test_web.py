"""轻量后台单页：静态挂载 + 页面契约。

不引入浏览器/DOM 测试框架（离线 demo，无 node/jsdom）。这里锁定三件事：

1. `/` 真的由应用返回，且不吞掉 API 路由；
2. 页面里确实存在 JS 会去取的键元素 id（`log/msg/send/changes/approver/...`）；
3. 页面确实引用了正确的端点与事件名——事件分支漏一个，字符串断言就会失败。

JS 的行为本体（流式解析、审批交互）无法在这里执行，由字符串契约 + API 侧
既有用例（`test_api_chat.py`、`test_api_changes.py`）共同约束。
"""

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
    assert "待审批" in r.text


@pytest.mark.parametrize("element_id", [
    "chat", "log", "msg", "send",        # 对话面板
    "side", "changes", "approver",       # 待审批面板
    "filter", "session",                 # 筛选与会话标识
])
async def test_index_exposes_key_element_ids(element_id):
    body = (await fetch_index()).text
    assert f'id="{element_id}"' in body


@pytest.mark.parametrize("reference", [
    "fetch('/chat'",                     # 对话（SSE）
    "'/changes?status='",                # 待审批列表
    "'/changes/'",                       # 决策路径前缀（拼 approve/reject）
    "'/approve'",                        # 通过
    "'/reject'",                         # 驳回
])
async def test_page_references_the_right_endpoints(reference):
    body = (await fetch_index()).text
    assert reference in body


@pytest.mark.parametrize("event", [
    "'session'", "'text_delta'", "'token'", "'tool_call'",
    "'change_proposal'", "'error'", "'turn_complete'",
])
async def test_page_handles_every_stream_event(event):
    body = (await fetch_index()).text
    assert f"case {event}" in body


@pytest.mark.parametrize("token", [
    "'[DONE]'",                          # 终止符
    "data:",                             # SSE 帧前缀
    "split('\\n\\n')",                   # 按空行切帧
    "stream: true",                      # 跨网络块解码（不切坏多字节字符）
    "'guardrail_rejected'",              # 409 护栏载荷
    "violations",                        # 违规清单
    "approver: approver",                # 通过请求体
    "reason: reason",                    # 驳回请求体（理由必填）
])
async def test_page_stream_and_approval_contract(token):
    body = (await fetch_index()).text
    assert token in body


async def test_proposal_cards_reflect_decision_status():
    # 提案卡片是提交时刻的快照，审批后要从 /changes 回读状态，不能一直停在"待审批"
    body = (await fetch_index()).text
    assert "syncProposalCards" in body
    assert "已通过（已生效）" in body
    assert "已驳回（未生效）" in body


async def test_page_is_offline_and_self_contained():
    body = (await fetch_index()).text
    # 离线 demo：不引任何外部资源（无 CDN、无外部字体、无构建产物）
    for marker in ("<link", "<script src", "cdn.", "http://", "https://"):
        assert marker not in body, marker
    # 系统字体栈 + 移动端单列断点
    assert "system-ui" in body
    assert "@media (max-width: 900px)" in body
    assert "flex-direction: column" in body


async def test_api_routes_still_work_alongside_static_mount():
    llm = ScriptedLLM([[{"text": "好"}]])
    async with make_client(llm) as client:
        listed = await client.get("/changes", params={"status": "pending"})
        # 静态挂载挂在最外层，但路由表里 API 先注册：/changes 必须仍是 JSON
        assert listed.status_code == 200
        assert "changes" in listed.json()
        assert listed.headers["content-type"].startswith("application/json")

        chat = await client.post("/chat", json={"session_id": "s", "message": "hi"})
        assert chat.status_code == 200
        assert chat.headers["content-type"].startswith("text/event-stream")
        assert chat.text.endswith("data: [DONE]\n\n")


async def test_health_endpoint_reports_ok():
    # 本机 IDE/端口探测会轮询 /health，缺了这个路由日志里全是 404
    async with make_client() as client:
        r = await client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


async def test_static_mount_does_not_swallow_unknown_paths():
    async with make_client() as client:
        r = await client.get("/no-such-page")
    assert r.status_code == 404
