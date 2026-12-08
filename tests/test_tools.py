import json

from pathlib import Path

from adapters.sqlite.backend import SQLiteMerchantBackend
from core.merchant_agent.knowledge import KnowledgeIndex
from core.merchant_agent.tools import TOOLS, TOOL_SCHEMAS, dispatch_tool

EXPECTED_TOOLS = {"list_products", "get_stock", "sales_summary",
                  "sales_trend", "propose_price_change", "propose_promo_campaign",
                  "search_policy", "save_memory"}


class SpyBackend(SQLiteMerchantBackend):
    def apply_change(self, *a, **k):
        raise AssertionError("工具不得触碰 apply_change")


def test_registry_excludes_write_effect_tools():
    assert "apply_change" not in TOOLS
    assert set(TOOLS) == EXPECTED_TOOLS
    assert len(TOOL_SCHEMAS) == 8


def test_invalid_arguments_return_structured_error():
    r = dispatch_tool("sales_summary", {"sku": "SKU-001", "window_days": -1}, SpyBackend(":memory:"))
    assert r["error"] == "invalid_argument" and "window_days" in r["field"]


def test_unknown_tool_lists_available():
    r = dispatch_tool("drop_table", {}, SpyBackend(":memory:"))
    assert r["error"] == "unknown_tool" and "list_products" in r["message"]


def test_read_tool_returns_json_safe_data():
    r = dispatch_tool("get_stock", {"skus": ["SKU-001"]}, SpyBackend(":memory:"))
    assert r["items"][0]["sku"] == "SKU-001"


def test_propose_price_change_stages_pending():
    b = SpyBackend(":memory:")
    r = dispatch_tool("propose_price_change", {
        "sku": "SKU-001", "new_price": 0.9 * b.get_product("SKU-001").list_price,
        "rationale": "库存高", "evidence": ["on_hand=380"]}, b)
    assert r["status"] == "pending" and r["change_id"]
    assert "待人工审批" in r["summary"]


# --- 追加：护栏式契约（Task 4/5 遗留 minor + 错误码分层） ---

def test_write_effect_methods_are_unreachable_through_registry():
    """结构性隔离：任何「生效/驳回/读取变更」的通道都不得出现在工具层。"""
    for name in ("apply_change", "reject_change", "stage_change", "get_change", "list_changes"):
        assert name not in TOOLS
        assert dispatch_tool(name, {}, SpyBackend(":memory:"))["error"] == "unknown_tool"


def test_unknown_sku_on_get_stock_is_reported_as_missing():
    r = dispatch_tool("get_stock", {"skus": ["SKU-001", "SKU-999"]}, SpyBackend(":memory:"))
    assert [i["sku"] for i in r["items"]] == ["SKU-001"]
    assert r["missing"] == ["SKU-999"]


def test_get_stock_items_follow_requested_order():
    r = dispatch_tool("get_stock", {"skus": ["SKU-003", "SKU-001", "SKU-002"]},
                      SpyBackend(":memory:"))
    assert [i["sku"] for i in r["items"]] == ["SKU-003", "SKU-001", "SKU-002"]


def test_stock_payload_is_json_safe():
    r = dispatch_tool("get_stock", {"skus": ["SKU-001"]}, SpyBackend(":memory:"))
    assert isinstance(r["items"][0]["updated_at"], str)
    json.dumps(r)


def test_stage_change_unknown_sku_is_not_found_not_tool_failed():
    r = dispatch_tool("propose_promo_campaign", {
        "sku": "SKU-999", "budget": 500, "rationale": "清库存", "evidence": ["on_hand=12"]},
        SpyBackend(":memory:"))
    assert r["error"] == "not_found" and "SKU-999" in r["message"]


def test_invalid_argument_message_carries_field_errors():
    r = dispatch_tool("propose_price_change", {
        "sku": "SKU-001", "new_price": -3, "rationale": "", "evidence": []},
        SpyBackend(":memory:"))
    assert r["error"] == "invalid_argument"
    assert r["field"] in {"new_price", "rationale", "evidence"}
    assert "参数校验失败" in r["message"]
    assert "new_price" in r["message"] or "rationale" in r["message"]


def test_window_days_upper_bound_never_reaches_backend():
    class Exploding(SQLiteMerchantBackend):
        def sales_summary(self, *a, **k):
            raise AssertionError("越界参数不得抵达 backend")

    r = dispatch_tool("sales_summary", {"sku": "SKU-001", "window_days": 91}, Exploding(":memory:"))
    assert r["error"] == "invalid_argument" and r["field"] == "window_days"


def test_missing_required_argument_is_invalid_argument():
    r = dispatch_tool("sales_summary", {}, SpyBackend(":memory:"))
    assert r["error"] == "invalid_argument" and r["field"] == "sku"


def test_tool_schemas_are_json_serializable_and_match_registry():
    assert {s["function"]["name"] for s in TOOL_SCHEMAS} == set(TOOLS)
    for schema in TOOL_SCHEMAS:
        assert schema["type"] == "function"
        assert schema["function"]["description"]
        assert schema["function"]["parameters"]["type"] == "object"
        json.dumps(schema, ensure_ascii=False)


def test_list_products_tool_passes_query_and_limit():
    r = dispatch_tool("list_products", {"query": "SKU-01", "limit": 3}, SpyBackend(":memory:"))
    assert len(r["items"]) == 3
    assert all("SKU-01" in p["sku"] for p in r["items"])


def test_sales_trend_tool_returns_points():
    r = dispatch_tool("sales_trend", {"sku": "SKU-001", "window_days": 7},
                      SpyBackend(":memory:"))
    assert r["trend"]["sku"] == "SKU-001"
    assert len(r["trend"]["points"]) == 7


def test_backend_failure_becomes_tool_failed():
    class Boom(SQLiteMerchantBackend):
        def list_products(self, *a, **k):
            raise RuntimeError("db down")

    r = dispatch_tool("list_products", {}, Boom(":memory:"))
    assert r["error"] == "tool_failed" and "db down" in r["message"]


def test_promo_tool_stages_pending_without_touching_prices():
    b = SpyBackend(":memory:")
    before = b.get_product("SKU-001").current_price
    r = dispatch_tool("propose_promo_campaign", {
        "sku": "SKU-001", "budget": 800, "duration_days": 5,
        "rationale": "旺季冲量", "evidence": ["units=120"]}, b)
    assert r["status"] == "pending" and r["change_id"]
    assert "待人工审批" in r["summary"]
    assert b.get_product("SKU-001").current_price == before


def test_read_only_tools_never_mutate_products():
    b = SpyBackend(":memory:")
    before = b.get_product("SKU-001").model_dump()
    for name, args in [("list_products", {}), ("get_stock", {"skus": ["SKU-001"]}),
                       ("sales_summary", {"sku": "SKU-001"}),
                       ("sales_trend", {"sku": "SKU-001"})]:
        assert "error" not in dispatch_tool(name, args, b)
    assert b.get_product("SKU-001").model_dump() == before


# --- 追加：review 修复（空白理由、非有限数值、宽松 JSON 解析） ---

def test_blank_rationale_is_invalid_argument_not_tool_failed():
    """空白理由必须在工具边界被拦下：invalid_argument，而非落到 ChangeProposal 变 tool_failed。"""
    b = SpyBackend(":memory:")
    r = dispatch_tool("propose_price_change", {
        "sku": "SKU-001", "new_price": 100, "rationale": "  ", "evidence": ["on_hand=1"]}, b)
    assert r["error"] == "invalid_argument" and "rationale" in r["field"]
    assert b.list_changes() == []

    r = dispatch_tool("propose_promo_campaign", {
        "sku": "SKU-001", "budget": 500, "rationale": "  ", "evidence": ["on_hand=1"]}, b)
    assert r["error"] == "invalid_argument" and "rationale" in r["field"]
    assert b.list_changes() == []


def test_non_finite_price_is_invalid_argument():
    b = SpyBackend(":memory:")
    for bad in (float("inf"), float("nan")):
        r = dispatch_tool("propose_price_change", {
            "sku": "SKU-001", "new_price": bad, "rationale": "清库存",
            "evidence": ["on_hand=1"]}, b)
        assert r["error"] == "invalid_argument" and r["field"] == "new_price"
    for bad in (float("inf"), float("nan")):
        r = dispatch_tool("propose_promo_campaign", {
            "sku": "SKU-001", "budget": bad, "rationale": "清库存",
            "evidence": ["on_hand=1"]}, b)
        assert r["error"] == "invalid_argument" and r["field"] == "budget"
    assert b.list_changes() == []


def test_json_string_arguments_are_parsed():
    """spec §13：模型把 function.arguments 给成字符串时也要能正常执行。"""
    r = dispatch_tool("get_stock", '{"skus": ["SKU-001"]}', SpyBackend(":memory:"))
    assert "error" not in r and r["items"][0]["sku"] == "SKU-001"

    b = SpyBackend(":memory:")
    r = dispatch_tool("propose_price_change", json.dumps({
        "sku": "SKU-001", "new_price": 100, "rationale": "库存高",
        "evidence": ["on_hand=380"], "sku_note": "忽略额外字段"}), b)
    assert r["status"] == "pending" and r["change_id"]


def test_malformed_json_string_arguments_is_invalid_argument():
    for bad in ('{"skus": [', "not json at all", ""):
        r = dispatch_tool("get_stock", bad, SpyBackend(":memory:"))
        assert r["error"] == "invalid_argument" and r["field"] == "arguments"
        assert "JSON" in r["message"]


def test_unknown_tool_still_wins_over_malformed_json():
    r = dispatch_tool("drop_table", "{", SpyBackend(":memory:"))
    assert r["error"] == "unknown_tool"


def test_huge_integer_literal_in_json_arguments_is_invalid_argument():
    """5000 位数字触发 int-string 上限（ValueError，非 JSONDecodeError），仍须结构化返回。"""
    r = dispatch_tool("get_stock", '{"skus": [' + "9" * 5000 + "]}", SpyBackend(":memory:"))
    assert r["error"] == "invalid_argument" and r["field"] == "arguments"


# --- 追加：政策知识库检索工具（search_policy） ---

POLICY_DOC = """# 价格保护

## 保护期

自签收之日起 15 天内可申请价格保护。
"""


def _knowledge(tmp_path):
    (tmp_path / "a.md").write_text(POLICY_DOC, encoding="utf-8")
    return KnowledgeIndex.build(tmp_path)


def test_search_policy_without_knowledge_returns_structured_error():
    r = dispatch_tool("search_policy", {"query": "价格保护"}, SpyBackend(":memory:"))
    assert r == {"error": "tool_failed", "message": "知识库未初始化"}


def test_search_policy_returns_passages(tmp_path):
    index = _knowledge(tmp_path)
    r = dispatch_tool("search_policy", {"query": "价格保护期"},
                      SpyBackend(":memory:"), index)
    assert r["query"] == "价格保护期"
    first = r["passages"][0]
    assert first["doc"] == "价格保护" and first["section"] == "保护期"
    assert isinstance(first["score"], float) and first["score"] > 0
    json.dumps(r, ensure_ascii=False)


def test_search_policy_no_hit_returns_empty_list(tmp_path):
    index = _knowledge(tmp_path)
    r = dispatch_tool("search_policy", {"query": "量子计算机"},
                      SpyBackend(":memory:"), index)
    assert r["passages"] == []


def test_search_policy_validates_arguments(tmp_path):
    index = _knowledge(tmp_path)
    r = dispatch_tool("search_policy", {"query": "  "}, SpyBackend(":memory:"), index)
    assert r["error"] == "invalid_argument" and r["field"] == "query"
    r = dispatch_tool("search_policy", {"query": "价格", "top_k": 6},
                      SpyBackend(":memory:"), index)
    assert r["error"] == "invalid_argument" and r["field"] == "top_k"


def test_search_policy_truncates_long_passage_to_400_chars(tmp_path):
    long_doc = "# 长文\n\n## 大节\n\n" + "退货规则说明。" * 100 + "\n"
    (tmp_path / "long.md").write_text(long_doc, encoding="utf-8")
    index = KnowledgeIndex.build(tmp_path)
    r = dispatch_tool("search_policy", {"query": "退货"}, SpyBackend(":memory:"), index)
    text = r["passages"][0]["text"]
    assert len(text) == 401 and text.endswith("…")


def test_save_memory_persists_through_store():
    from adapters.sqlite.memory_store import SqliteMemoryStore

    backend = SpyBackend(":memory:")
    store = SqliteMemoryStore(backend.conn)
    r = dispatch_tool("save_memory",
                      {"content": "不接受到 8 折以下", "category": "constraint"},
                      backend, memory_store=store)
    assert r["duplicate"] is False and r["category"] == "constraint"
    assert [m.content for m in store.list_active()] == ["不接受到 8 折以下"]


def test_save_memory_duplicate_is_flagged():
    from adapters.sqlite.memory_store import SqliteMemoryStore

    backend = SpyBackend(":memory:")
    store = SqliteMemoryStore(backend.conn)
    first = dispatch_tool("save_memory", {"content": "主打户外用品"},
                          backend, memory_store=store)
    second = dispatch_tool("save_memory", {"content": "主打户外用品"},
                           backend, memory_store=store)
    assert second["duplicate"] is True and second["id"] == first["id"]


def test_save_memory_requires_store():
    r = dispatch_tool("save_memory", {"content": "主打户外用品"},
                      SpyBackend(":memory:"))
    assert r["error"] == "tool_failed" and "记忆未初始化" in r["message"]


def test_save_memory_rejects_invalid_arguments():
    backend = SpyBackend(":memory:")
    from adapters.sqlite.memory_store import SqliteMemoryStore

    store = SqliteMemoryStore(backend.conn)
    short = dispatch_tool("save_memory", {"content": "    "}, backend, memory_store=store)
    bad_cat = dispatch_tool("save_memory",
                            {"content": "主打户外用品", "category": "secret"},
                            backend, memory_store=store)
    assert short["error"] == "invalid_argument"
    assert bad_cat["error"] == "invalid_argument"
