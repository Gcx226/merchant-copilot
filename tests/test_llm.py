"""LLM 抽象层测试：重试策略、OpenAI 兼容客户端的流式聚合、脚本化替身。

全部用例离线：真实客户端只被构造（不发请求），随后用假对象替换 `_client`，
重试用例用假 `create` 抛真实 openai 异常，并打桩 `asyncio.sleep` 以免真睡。
"""

from types import SimpleNamespace

import httpx
import openai

from core.merchant_agent.llm import LLMClient, OpenAIChatClient, with_retry
from core.merchant_agent.tools import TOOL_SCHEMAS
from tests.fakes import ScriptedLLM

REQUEST = httpx.Request("POST", "https://example.invalid/v1/chat/completions")


# ---------- with_retry ----------


async def test_with_retry_retries_then_succeeds():
    class Boom(Exception):
        pass

    calls = {"n": 0}

    async def factory():
        calls["n"] += 1
        if calls["n"] < 3:
            raise Boom()
        return "ok"

    assert await with_retry(factory, attempts=3, base_delay=0, retry_on=(Boom,)) == "ok"
    assert calls["n"] == 3


async def test_with_retry_reraises_after_exhaustion_with_backoff(monkeypatch):
    class Boom(Exception):
        pass

    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr("core.merchant_agent.llm.asyncio.sleep", fake_sleep)

    calls = {"n": 0}

    async def factory():
        calls["n"] += 1
        raise Boom()

    try:
        await with_retry(factory, attempts=3, base_delay=0.5, retry_on=(Boom,))
    except Boom:
        pass
    else:
        raise AssertionError("with_retry 应在耗尽尝试后抛出最后一次异常")

    assert calls["n"] == 3
    assert delays == [0.5, 1.0]  # 最后一次失败不再等待


async def test_with_retry_does_not_retry_non_retryable(monkeypatch):
    class Boom(Exception):
        pass

    async def fake_sleep(delay: float) -> None:  # noqa: ARG001
        raise AssertionError("不可重试异常不应触发退避")

    monkeypatch.setattr("core.merchant_agent.llm.asyncio.sleep", fake_sleep)

    calls = {"n": 0}

    async def factory():
        calls["n"] += 1
        raise ValueError("bad request")

    try:
        await with_retry(factory, attempts=3, base_delay=0.5, retry_on=(Boom,))
    except ValueError:
        pass
    else:
        raise AssertionError("不可重试异常应原样抛出")

    assert calls["n"] == 1


# ---------- ScriptedLLM ----------


async def test_scripted_llm_replays_turns():
    llm = ScriptedLLM([[{"text": "你好"}], [{"tool_calls": [{"id": "t1", "name": "get_stock",
                                                            "arguments": {"skus": ["SKU-001"]}}]}]])
    first = [c async for c in llm.stream_chat([], [])]
    second = [c async for c in llm.stream_chat([], [])]
    assert first == [{"text": "你好"}]
    assert second[0]["tool_calls"][0]["name"] == "get_stock"
    assert llm.calls == 2


async def test_empty_script_yields_nothing():
    llm = ScriptedLLM([])
    assert [c async for c in llm.stream_chat([], [])] == []


async def test_scripted_llm_records_received_messages():
    llm = ScriptedLLM([[{"text": "ok"}]])
    messages = [{"role": "user", "content": "hi"}]
    [c async for c in llm.stream_chat(messages, TOOL_SCHEMAS)]
    assert llm.received[0]["messages"] == messages
    assert llm.received[0]["tools"] == TOOL_SCHEMAS


async def test_scripted_llm_received_snapshot_is_deep_copied():
    # 记录必须是快照：调用方事后原地改写 messages 里的 dict，历史不能被改写
    llm = ScriptedLLM([[{"text": "ok"}]])
    messages = [{"role": "user", "content": "hi"}]
    [c async for c in llm.stream_chat(messages, TOOL_SCHEMAS)]
    messages[0]["content"] = "被改写"
    messages.append({"role": "assistant", "content": "后加"})
    assert llm.received[0]["messages"] == [{"role": "user", "content": "hi"}]


def test_scripted_llm_satisfies_llm_client_protocol():
    assert isinstance(ScriptedLLM([]), LLMClient)
    assert isinstance(OpenAIChatClient(api_key="sk-test"), LLMClient)


# ---------- OpenAIChatClient ----------


def _delta(content: str | None = None, tool_calls: list | None = None) -> SimpleNamespace:
    return SimpleNamespace(choices=[SimpleNamespace(
        delta=SimpleNamespace(content=content, tool_calls=tool_calls))])


def _tool_call(index: int, id_: str | None = None, name: str | None = None,
               arguments: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(index=index, id=id_,
                           function=SimpleNamespace(name=name, arguments=arguments))


class FakeStream:
    def __init__(self, events: list) -> None:
        self._events = events

    def __aiter__(self):
        async def gen():
            for event in self._events:
                yield event

        return gen()


class ClosingFakeStream(FakeStream):
    """带 `close` 的假流：记录底层流是否被关闭。"""

    def __init__(self, events: list) -> None:
        super().__init__(events)
        self.closed = False

    async def close(self) -> None:
        self.closed = True


class FakeCompletions:
    """记录每次 create 的 kwargs，按 behavior(第几次, kwargs) 返回异步流或抛异常。"""

    def __init__(self, behavior) -> None:
        self._behavior = behavior
        self.calls: list[dict] = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return self._behavior(len(self.calls), kwargs)


def _client() -> OpenAIChatClient:
    # 只构造，不发请求；base_url 是不可解析的占位域，误发请求也会立刻失败
    return OpenAIChatClient(model="test-model", api_key="sk-test",
                            base_url="https://example.invalid/v1")


def _wire(client: OpenAIChatClient, behavior) -> FakeCompletions:
    completions = FakeCompletions(behavior)
    client._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    return completions


async def test_openai_client_streams_text_chunks():
    client = _client()
    _wire(client, lambda n, k: FakeStream([
        SimpleNamespace(choices=[]),  # 空 choices 事件应被跳过
        _delta(content="你好"),
        _delta(content="，世界"),
    ]))
    chunks = [c async for c in client.stream_chat([{"role": "user", "content": "hi"}], [])]
    assert chunks == [{"text": "你好"}, {"text": "，世界"}]


async def test_openai_client_aggregates_tool_call_deltas():
    client = _client()
    _wire(client, lambda n, k: FakeStream([
        _delta(content="查询中"),
        _delta(tool_calls=[_tool_call(0, id_="call_1", name="get_stock",
                                      arguments='{"skus":[')]),
        _delta(tool_calls=[_tool_call(0, arguments='"SKU-001"]}')]),
    ]))
    chunks = [c async for c in client.stream_chat([{"role": "user", "content": "hi"}], TOOL_SCHEMAS)]
    assert chunks == [{"text": "查询中"},
                      {"tool_calls": [{"id": "call_1", "name": "get_stock",
                                       "arguments": {"skus": ["SKU-001"]}}]}]


async def test_openai_client_falls_back_to_empty_arguments_on_bad_json():
    client = _client()
    _wire(client, lambda n, k: FakeStream([
        _delta(tool_calls=[_tool_call(0, id_="c1", name="get_stock", arguments="{oops")]),
    ]))
    chunks = [c async for c in client.stream_chat([{"role": "user", "content": "hi"}], [])]
    assert chunks == [{"tool_calls": [{"id": "c1", "name": "get_stock", "arguments": {}}]}]


async def test_openai_client_falls_back_to_empty_arguments_on_null_json():
    # "null" 是合法 JSON 但解析成 None，不是 dict；工具层只接受对象参数
    client = _client()
    _wire(client, lambda n, k: FakeStream([
        _delta(tool_calls=[_tool_call(0, id_="c1", name="get_stock", arguments="null")]),
    ]))
    chunks = [c async for c in client.stream_chat([{"role": "user", "content": "hi"}], [])]
    assert chunks == [{"tool_calls": [{"id": "c1", "name": "get_stock", "arguments": {}}]}]


async def test_openai_client_falls_back_to_empty_arguments_on_unparsable_values():
    # 非法 JSON 之外还有两类「参数没法解析」：超长整数字面量（ValueError）与极深
    # 嵌套（RecursionError）。它们同样只能让单次调用的参数降级，绝不能中止整轮。
    for bad in ("9" * 5000, "[" * 2000):
        client = _client()
        _wire(client, lambda n, k: FakeStream([
            _delta(tool_calls=[_tool_call(0, id_="c1", name="get_stock", arguments=bad)]),
        ]))
        chunks = [c async for c in client.stream_chat([{"role": "user", "content": "hi"}], [])]
        assert chunks == [{"tool_calls": [{"id": "c1", "name": "get_stock", "arguments": {}}]}]


async def test_openai_client_synthesizes_missing_tool_call_ids():
    # 部分兼容服务不下发 id：合成 id 必须非空且互不相同，否则严格端点会拒绝
    # 重复 id，历史修复也无法按 id 配对 tool 回复。
    client = _client()
    _wire(client, lambda n, k: FakeStream([
        _delta(tool_calls=[_tool_call(0, name="get_stock", arguments="{}")]),
        _delta(tool_calls=[_tool_call(1, name="list_products", arguments="{}")]),
    ]))
    chunks = [c async for c in client.stream_chat([{"role": "user", "content": "hi"}], [])]
    calls = chunks[0]["tool_calls"]
    ids = [call["id"] for call in calls]
    assert all(ids), f"合成的 id 不能为空: {ids}"
    assert len(set(ids)) == 2, f"合成的 id 必须互不相同: {ids}"


async def test_openai_client_closes_stream_when_iteration_abandoned():
    client = _client()
    stream = ClosingFakeStream([_delta(content="一"), _delta(content="二")])
    _wire(client, lambda n, k: stream)

    chunks = client.stream_chat([{"role": "user", "content": "hi"}], [])
    async for chunk in chunks:
        assert chunk == {"text": "一"}
        break
    assert stream.closed is False  # break 不会自动关闭异步生成器
    # aclose 把 GeneratorExit 送进实现里的 finally，从而释放底层流
    await chunks.aclose()
    assert stream.closed is True


async def test_openai_client_passes_tools_and_omits_when_empty():
    client = _client()
    completions = _wire(client, lambda n, k: FakeStream([_delta(content="x")]))
    [c async for c in client.stream_chat([{"role": "user", "content": "hi"}], TOOL_SCHEMAS)]
    [c async for c in client.stream_chat([{"role": "user", "content": "hi"}], [])]
    with_tools, without_tools = completions.calls
    assert with_tools["tools"] == TOOL_SCHEMAS
    assert with_tools["stream"] is True
    assert with_tools["model"] == "test-model"
    # tools=null 会被部分 OpenAI 兼容服务判为非法参数，空工具时应整键省略
    assert "tools" not in without_tools


async def test_openai_client_retries_retryable_errors(monkeypatch):
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr("core.merchant_agent.llm.asyncio.sleep", fake_sleep)

    client = _client()

    def behavior(n: int, kwargs: dict):
        if n < 3:
            raise openai.APITimeoutError(request=REQUEST)
        return FakeStream([_delta(content="ok")])

    completions = _wire(client, behavior)
    chunks = [c async for c in client.stream_chat([{"role": "user", "content": "hi"}], [])]
    assert chunks == [{"text": "ok"}]
    assert len(completions.calls) == 3
    assert delays == [0.5, 1.0]


async def test_openai_client_does_not_retry_bad_request(monkeypatch):
    async def fake_sleep(delay: float) -> None:  # noqa: ARG001
        raise AssertionError("400 类错误不应重试")

    monkeypatch.setattr("core.merchant_agent.llm.asyncio.sleep", fake_sleep)

    client = _client()

    def behavior(n: int, kwargs: dict):
        raise openai.BadRequestError("bad", response=httpx.Response(400, request=REQUEST),
                                     body=None)

    completions = _wire(client, behavior)
    try:
        [c async for c in client.stream_chat([{"role": "user", "content": "hi"}], [])]
    except openai.BadRequestError:
        pass
    else:
        raise AssertionError("BadRequestError 应直接抛给调用方")

    assert len(completions.calls) == 1


def test_model_defaults_from_env(monkeypatch):
    monkeypatch.setenv("MERCHANT_LLM_MODEL", "qwen-plus")
    assert OpenAIChatClient(api_key="sk-test").model == "qwen-plus"
    monkeypatch.delenv("MERCHANT_LLM_MODEL")
    assert OpenAIChatClient(api_key="sk-test").model == "deepseek-chat"


def test_client_construction_is_lazy(monkeypatch):
    # 没有 key 也能构造对象（导入/装配不依赖 .env），真正发请求时才报错
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    client = OpenAIChatClient()
    assert client._client is None
    try:
        client._ensure_client()
    except openai.OpenAIError:
        pass
    else:
        raise AssertionError("缺少 api_key 时应在建连阶段抛出 OpenAIError")
