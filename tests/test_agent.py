import json

from adapters.sqlite.backend import SQLiteMerchantBackend
from core.merchant_agent.agent import Agent
from tests.fakes import ScriptedLLM


async def collect(agent, messages, text):
    return [e async for e in agent.stream_turn(messages, text)]


async def test_plain_text_turn_completes():
    agent = Agent(SQLiteMerchantBackend(":memory:"), ScriptedLLM([[{"text": "你好"}]]), "sys")
    msgs = []
    events = await collect(agent, msgs, "hi")
    assert [e["type"] for e in events] == ["text_delta", "turn_complete"]
    assert msgs[0] == {"role": "user", "content": "hi"}
    assert msgs[-1]["role"] == "assistant"


async def test_tool_call_then_answer():
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "get_stock", "arguments": {"skus": ["SKU-012"]}}]}],
        [{"text": "SKU-012 现货 48 件"}],
    ])
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys")
    msgs = []
    events = await collect(agent, msgs, "SKU-012 库存多少")
    types = [e["type"] for e in events]
    assert types == ["tool_call", "text_delta", "turn_complete"]
    assert any(m["role"] == "tool" for m in msgs)
    assert "48" in json.loads([m for m in msgs if m["role"] == "tool"][0]["content"])["items"][0].__str__()


async def test_max_steps_guard():
    loop = [[{"tool_calls": [{"id": "t", "name": "list_products", "arguments": {}}]}]]
    llm = ScriptedLLM(loop * 10)
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys", max_steps=3)
    events = await collect(agent, [], "loop")
    assert events[-1] == {"type": "turn_complete", "reason": "max_steps"}
    assert llm.calls == 3


async def test_bad_tool_arguments_are_fed_back():
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "sales_summary", "arguments": {"sku": "SKU-001", "window_days": -5}}]}],
        [{"text": "参数有误，请重试"}],
    ])
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys")
    msgs = []
    await collect(agent, msgs, "x")
    tool_msg = [m for m in msgs if m["role"] == "tool"][0]
    assert json.loads(tool_msg["content"])["error"] == "invalid_argument"


async def test_tool_payload_reaches_history():
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "get_stock", "arguments": {"skus": ["SKU-012"]}}]}],
        [{"text": "ok"}],
    ])
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys")
    msgs = []
    await collect(agent, msgs, "x")
    payload = json.loads([m for m in msgs if m["role"] == "tool"][0]["content"])
    assert payload["items"][0]["sku"] == "SKU-012"


async def test_change_proposal_event_emitted():
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "propose_price_change", "arguments": {
            "sku": "SKU-001", "new_price": 50.0, "rationale": "库存高", "evidence": ["on_hand=380"]}}]}],
        [{"text": "已提交待审批"}],
    ])
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys")
    events = await collect(agent, [], "降价")
    assert any(e["type"] == "change_proposal" for e in events)


# --- 追加：Resolutions 里未被上面覆盖的契约 ---


async def test_text_streams_token_by_token_before_turn_end():
    """文本必须边到边吐：先收到 text_delta，才收到 turn_complete。"""
    llm = ScriptedLLM([[{"text": "你"}, {"text": "好"}]])
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys")
    events = await collect(agent, [], "hi")
    assert events == [{"type": "text_delta", "text": "你"},
                      {"type": "text_delta", "text": "好"},
                      {"type": "turn_complete", "reason": "end_turn"}]


async def test_multiple_tool_calls_in_one_turn_all_dispatched():
    """一轮多个工具调用：按序全部执行，单条失败不跳过其余。"""
    llm = ScriptedLLM([
        [{"tool_calls": [
            {"id": "t1", "name": "get_stock", "arguments": {"skus": ["SKU-012"]}},
            {"id": "t2", "name": "sales_summary", "arguments": {"sku": "SKU-001", "window_days": -1}},
            {"id": "t3", "name": "list_products", "arguments": {"query": "SKU-00"}},
        ]}],
        [{"text": "完成"}],
    ])
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys")
    msgs = []
    events = await collect(agent, msgs, "多工具")
    assert [e["name"] for e in events if e["type"] == "tool_call"] == [
        "get_stock", "sales_summary", "list_products"]
    tool_msgs = [m for m in msgs if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["t1", "t2", "t3"]
    assert json.loads(tool_msgs[0]["content"])["items"][0]["sku"] == "SKU-012"
    assert json.loads(tool_msgs[1]["content"])["error"] == "invalid_argument"
    assert json.loads(tool_msgs[2]["content"])["items"]


async def test_max_steps_emits_chinese_notice_before_completion():
    """触顶不能静默丢轮：先给出中文提示，再以 max_steps 收尾。"""
    loop = [[{"tool_calls": [{"id": "t", "name": "list_products", "arguments": {}}]}]]
    llm = ScriptedLLM(loop * 5)
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys", max_steps=2)
    events = await collect(agent, [], "loop")
    notice = events[-2]
    assert notice["type"] == "error"
    assert "最大" in notice["message"] and str(agent.max_steps) in notice["message"]
    assert events[-1] == {"type": "turn_complete", "reason": "max_steps"}


async def test_assistant_tool_calls_message_matches_openai_shape():
    """回灌给模型的 assistant 消息必须是 OpenAI 形状，且 system 只出现一次。"""
    llm = ScriptedLLM([
        [{"text": "查一下"},
         {"tool_calls": [{"id": "t1", "name": "get_stock", "arguments": {"skus": ["SKU-012"]}}]}],
        [{"text": "ok"}],
    ])
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys")
    msgs = []
    await collect(agent, msgs, "x")
    assistant = [m for m in msgs if m["role"] == "assistant" and m.get("tool_calls")][0]
    assert assistant["content"] == "查一下"
    call = assistant["tool_calls"][0]
    assert call["type"] == "function"
    assert call["function"]["name"] == "get_stock"
    assert json.loads(call["function"]["arguments"]) == {"skus": ["SKU-012"]}
    # 第二轮请求：system + 全部历史（user/assistant/tool），且 system 仅一条
    second = llm.received[1]["messages"]
    assert second[0] == {"role": "system", "content": "sys"}
    assert [m["role"] for m in second] == ["system", "user", "assistant", "tool"]


async def test_events_are_json_serializable():
    """SSE 直接序列化事件，任何事件都必须能 json.dumps。"""
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "propose_price_change", "arguments": {
            "sku": "SKU-001", "new_price": 50.0, "rationale": "库存高", "evidence": ["on_hand=380"]}}]}],
        [{"text": "已提交待审批"}],
    ])
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys")
    events = await collect(agent, [], "降价")
    for event in events:
        json.dumps(event, ensure_ascii=False)
