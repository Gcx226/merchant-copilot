import json

import pytest

from adapters.sqlite.backend import SQLiteMerchantBackend
from adapters.sqlite.conversation_store import TITLE_MAX_CHARS, SqliteConversationStore


@pytest.fixture
def store():
    return SqliteConversationStore(SQLiteMerchantBackend(":memory:").conn)


def history(*pairs) -> list[dict]:
    messages = []
    for question, answer in pairs:
        messages.append({"role": "user", "content": question})
        messages.append({"role": "assistant", "content": answer})
    return messages


def test_save_derives_title_from_first_user_message(store):
    assert store.save("c1", history(("库存怎么补", "先看销量"))) is True
    record = store.load("c1")
    assert record["title"] == "库存怎么补"
    assert record["history"] == history(("库存怎么补", "先看销量"))


def test_long_first_question_is_truncated(store):
    question = "甲" * (TITLE_MAX_CHARS + 8)
    store.save("c1", history((question, "答")))
    title = store.load("c1")["title"]
    assert title == "甲" * TITLE_MAX_CHARS + "…"


def test_save_updates_history_but_keeps_the_title(store):
    store.save("c1", history(("第一问", "一")))
    store.save("c1", history(("第一问", "一"), ("第二问", "二")))
    record = store.load("c1")
    assert record["title"] == "第一问"
    assert record["history"] == history(("第一问", "一"), ("第二问", "二"))


def test_save_without_user_message_creates_nothing(store):
    assert store.save("c1", [{"role": "assistant", "content": "你好"}]) is False
    assert store.list_summaries() == []
    assert store.load("c1") is None


def test_load_returns_none_for_unknown_id(store):
    assert store.load("nope") is None


def test_list_summaries_newest_first_with_user_message_counts(store):
    store.save("a", history(("一", "1")))
    store.save("b", history(("二", "2"), ("三", "3")))
    store.save("a", history(("一", "1"), ("四", "4")))  # a 更新到最新
    items = store.list_summaries()
    assert [item.id for item in items] == ["a", "b"]
    assert [item.message_count for item in items] == [2, 2]
    assert items[1].title == "二"


def test_list_summaries_honours_limit(store):
    for i in range(5):
        store.save(f"c{i}", history((f"第{i}问", "答")))
    assert [item.id for item in store.list_summaries(limit=3)] == ["c4", "c3", "c2"]


def test_delete_reports_whether_row_existed(store):
    store.save("c1", history(("问", "答")))
    assert store.delete("c1") is True
    assert store.delete("c1") is False
    assert store.list_summaries() == []


def test_history_is_stored_as_json_roundtrip(store):
    messages = [{"role": "user", "content": "问"},
                {"role": "assistant", "content": None,
                 "tool_calls": [{"id": "t1", "type": "function",
                                 "function": {"name": "get_stock",
                                              "arguments": json.dumps({"skus": ["SKU-001"]})}}]}]
    store.save("c1", messages)
    assert store.load("c1")["history"] == messages
