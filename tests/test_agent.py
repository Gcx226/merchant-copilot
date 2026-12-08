import json
from datetime import datetime

from adapters.sqlite.backend import SQLiteMerchantBackend
from core.merchant_agent.agent import Agent
from core.merchant_agent.knowledge import KnowledgeIndex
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


# --- 追加：评审发现（中断安全 / 结果序列化兜底 / 触顶历史自描述） ---


def _announced_ids(messages):
    """历史里所有 assistant(tool_calls) 宣布过的 call id。"""
    return [c["id"] for m in messages if m.get("tool_calls") for c in m["tool_calls"]]


def _tool_replies(messages):
    return {m["tool_call_id"]: json.loads(m["content"])
            for m in messages if m["role"] == "tool"}


async def test_aclose_mid_turn_backfills_missing_tool_replies():
    """调用方在第二个 tool_call 事件处 aclose()：已完成的保留真实结果，
    没来得及回灌的必须补一条 interrupted 占位，历史绝不能留下悬空的 assistant(tool_calls)。"""
    llm = ScriptedLLM([[{"tool_calls": [
        {"id": "t1", "name": "list_products", "arguments": {}},
        {"id": "t2", "name": "get_stock", "arguments": {"skus": ["SKU-012"]}},
    ]}]])
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys")
    msgs = []
    gen = agent.stream_turn(msgs, "中断")
    seen = 0
    async for event in gen:
        if event["type"] == "tool_call":
            seen += 1
            if seen == 2:  # t1 已执行完并回灌，t2 刚宣告、结果还没写
                break
    await gen.aclose()

    assert seen == 2
    announced = _announced_ids(msgs)
    assert announced == ["t1", "t2"]
    replies = _tool_replies(msgs)
    assert set(replies) == set(announced)  # 每个 id 都有配对回复
    assert replies["t2"] == {"error": "interrupted",
                             "message": "本轮被中断，工具结果缺失"}
    assert replies["t1"]["items"]  # 已完成的那条没被占位覆盖


async def test_three_tool_calls_in_one_turn_consume_one_step():
    """同一轮三条工具调用只算一步 max_steps：两步预算足够跑完并得出正文。"""
    llm = ScriptedLLM([
        [{"tool_calls": [
            {"id": "t1", "name": "get_stock", "arguments": {"skus": ["SKU-012"]}},
            {"id": "t2", "name": "list_products", "arguments": {}},
            {"id": "t3", "name": "sales_summary", "arguments": {"sku": "SKU-001"}},
        ]}],
        [{"text": "完成"}],
    ])
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys", max_steps=2)
    msgs = []
    events = await collect(agent, msgs, "多工具")
    assert llm.calls == 2
    assert events[-1] == {"type": "turn_complete", "reason": "end_turn"}
    assert len([m for m in msgs if m.get("tool_calls")]) == 1
    assert msgs[-1] == {"role": "assistant", "content": "完成"}


async def test_max_steps_leaves_assistant_notice_in_history():
    """触顶时历史要以 assistant 说明收尾，而不是停在悬空的 tool 消息上。"""
    loop = [[{"tool_calls": [{"id": "t", "name": "list_products", "arguments": {}}]}]]
    llm = ScriptedLLM(loop * 5)
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys", max_steps=2)
    msgs = []
    await collect(agent, msgs, "loop")

    last = msgs[-1]
    assert last["role"] == "assistant"
    assert "tool_calls" not in last
    assert "最大步数" in last["content"] and str(agent.max_steps) in last["content"]
    # 配对不变式同样成立：announced id 与 tool 回复一一对应
    assert set(_tool_replies(msgs)) == set(_announced_ids(msgs))


async def test_normal_tool_turn_has_no_error_event():
    """正常工具轮不该出现 error：error 只属于触顶等流程性提示。"""
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "get_stock", "arguments": {"skus": ["SKU-012"]}}]}],
        [{"text": "SKU-012 现货 48 件"}],
    ])
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys")
    events = await collect(agent, [], "库存")
    types = [e["type"] for e in events]
    assert "error" not in types
    assert types[-1] == "turn_complete"
    assert events[-1] == {"type": "turn_complete", "reason": "end_turn"}


async def test_non_json_native_tool_result_does_not_abort_turn():
    """工具返回 datetime 这类非 JSON 原生值：序列化兜底为 str，整轮照常收尾。"""

    class WeirdResultAgent(Agent):
        def _run_tool(self, call):
            return {"items": [], "generated_at": datetime(2026, 1, 2, 3, 4, 5)}

    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "list_products", "arguments": {}}]}],
        [{"text": "ok"}],
    ])
    agent = WeirdResultAgent(SQLiteMerchantBackend(":memory:"), llm, "sys")
    msgs = []
    events = await collect(agent, msgs, "x")
    assert events[-1] == {"type": "turn_complete", "reason": "end_turn"}
    payload = _tool_replies(msgs)["t1"]
    assert payload["generated_at"] == "2026-01-02 03:04:05"


# --- 追加：提案事件前先落工具回复（取消在 change_proposal 处不重复暂存） ---


async def test_cancel_at_change_proposal_keeps_real_result_in_history():
    """调用方恰在 change_proposal 事件处取消：变更此刻已暂存进库，
    历史必须记真实 change_id 而不是 interrupted 占位——否则下一轮模型
    会以为没成功，再暂存一份重复变更。"""
    backend = SQLiteMerchantBackend(":memory:")
    llm = ScriptedLLM([[{"tool_calls": [{"id": "t1", "name": "propose_price_change",
                                        "arguments": {
                                            "sku": "SKU-001", "new_price": 50.0,
                                            "rationale": "库存高",
                                            "evidence": ["on_hand=380"]}}]}]])
    agent = Agent(backend, llm, "sys")
    msgs = []
    gen = agent.stream_turn(msgs, "降价")
    async for event in gen:
        if event["type"] == "change_proposal":
            proposed = event["change"]
            break
    await gen.aclose()

    reply = _tool_replies(msgs)["t1"]
    assert reply == proposed  # 真实结果，不是 interrupted 占位
    assert reply["change_id"]
    assert "error" not in reply
    # 取消不该引发重复暂存：库里恰好一条，且就是历史里那条
    assert [c.id for c in backend.list_changes()] == [proposed["change_id"]]


# --- 追加：知识库注入与 tool_result 事件（只对 search_policy 发引用） ---


async def test_search_policy_emits_tool_result_with_citations(tmp_path):
    (tmp_path / "a.md").write_text(
        "# 价格保护\n\n## 保护期\n\n自签收之日起 15 天内可申请价格保护。\n",
        encoding="utf-8")
    index = KnowledgeIndex.build(tmp_path)
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "search_policy",
                          "arguments": {"query": "价格保护期"}}]}],
        [{"text": "价格保护期为 15 天（《价格保护》·保护期）"}],
    ])
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys", knowledge=index)
    msgs = []
    events = await collect(agent, msgs, "价格保护期多久")
    assert [e["type"] for e in events] == [
        "tool_call", "tool_result", "text_delta", "turn_complete"]
    assert events[1] == {"type": "tool_result", "name": "search_policy",
                         "citations": [{"doc": "价格保护", "section": "保护期"}]}
    tool_msg = [m for m in msgs if m["role"] == "tool"][0]
    assert json.loads(tool_msg["content"])["passages"][0]["section"] == "保护期"


async def test_non_policy_tools_do_not_emit_tool_result():
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "get_stock",
                          "arguments": {"skus": ["SKU-012"]}}]}],
        [{"text": "ok"}],
    ])
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys")
    events = await collect(agent, [], "x")
    assert "tool_result" not in [e["type"] for e in events]


async def test_failed_search_policy_does_not_emit_tool_result():
    """检索失败（未注入知识库 → tool_failed）不得发 tool_result：引用 chip
    只应出现在真正拿到 passages 的那次调用上，否则前端会显示空/假的引用。"""
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "search_policy",
                          "arguments": {"query": "价格保护期"}}]}],
        [{"text": "知识库暂不可用"}],
    ])
    # 不传 knowledge：dispatch 返回 tool_failed / 知识库未初始化
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys")
    msgs = []
    events = await collect(agent, msgs, "价格保护期多久")
    types = [e["type"] for e in events]
    assert "tool_call" in types
    assert "tool_result" not in types
    assert "turn_complete" in types
    assert events[-1] == {"type": "turn_complete", "reason": "end_turn"}
    assert _tool_replies(msgs)["t1"]["error"] == "tool_failed"


# --- 追加：save_memory 与 memory_saved 事件（仅成功时发） ---


async def test_save_memory_emits_memory_saved_event():
    from adapters.sqlite.memory_store import SqliteMemoryStore

    backend = SQLiteMerchantBackend(":memory:")
    store = SqliteMemoryStore(backend.conn)
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "save_memory",
                          "arguments": {"content": "不接受到 8 折以下",
                                        "category": "constraint"}}]}],
        [{"text": "记住了"}],
    ])
    agent = Agent(backend, llm, "sys", memory_store=store)
    msgs = []
    events = await collect(agent, msgs, "记一下：不接受到 8 折以下")
    assert [e["type"] for e in events] == [
        "tool_call", "memory_saved", "text_delta", "turn_complete"]
    assert events[1] == {"type": "memory_saved", "content": "不接受到 8 折以下",
                         "category": "constraint", "duplicate": False}
    # 事件发出前工具回复已进历史：模型下一轮看到的是真实结果
    tool_msg = [m for m in msgs if m["role"] == "tool"][0]
    assert json.loads(tool_msg["content"])["id"] == store.list_active()[0].id


async def test_failed_save_memory_does_not_emit_event():
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "save_memory",
                          "arguments": {"content": "主打户外用品"}}]}],
        [{"text": "记忆暂不可用"}],
    ])
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys")
    events = await collect(agent, [], "记住主打户外用品")
    assert "memory_saved" not in [e["type"] for e in events]
