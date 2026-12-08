"""会话历史持久化：与业务后端共用同一条 SQLite 连接（单进程 WAL）。

每个会话把整份 OpenAI 契约历史以 JSON 存一行——演示场景历史量级小，
换来「原样存取、不拆表再拼 tool_calls」的确定性。
"""

import json
from dataclasses import dataclass
from datetime import datetime, timezone

__all__ = ["ConversationSummary", "SqliteConversationStore", "TITLE_MAX_CHARS",
           "derive_title"]

TITLE_MAX_CHARS = 24


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def derive_title(history: list[dict]) -> str:
    """标题取首条有内容的用户消息；超过上限截断加省略号。"""
    for message in history:
        if message.get("role") != "user":
            continue
        text = " ".join(str(message.get("content") or "").split())
        if not text:
            continue
        return text[:TITLE_MAX_CHARS] + ("…" if len(text) > TITLE_MAX_CHARS else "")
    return ""


@dataclass(frozen=True)
class ConversationSummary:
    id: str
    title: str
    created_at: str
    updated_at: str
    message_count: int


class SqliteConversationStore:
    def __init__(self, conn):
        self.conn = conn

    def load(self, conversation_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT id, title, history, created_at, updated_at "
            "FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        if row is None:
            return None
        return {"id": row["id"], "title": row["title"],
                "history": json.loads(row["history"]),
                "created_at": row["created_at"], "updated_at": row["updated_at"]}

    def list_summaries(self, limit: int = 50) -> list[ConversationSummary]:
        rows = self.conn.execute(
            "SELECT id, title, history, created_at, updated_at FROM conversations "
            "ORDER BY updated_at DESC, rowid DESC LIMIT ?", (limit,)).fetchall()
        return [ConversationSummary(
            id=row["id"], title=row["title"],
            created_at=row["created_at"], updated_at=row["updated_at"],
            message_count=sum(1 for m in json.loads(row["history"])
                              if m.get("role") == "user"),
        ) for row in rows]

    def save(self, conversation_id: str, history: list[dict]) -> bool:
        """整份历史 upsert；没有用户消息（也就没有标题）时不落库。"""
        title = derive_title(history)
        if not title:
            return False
        payload = json.dumps(history, ensure_ascii=False)
        now = _now()
        row = self.conn.execute("SELECT id FROM conversations WHERE id = ?",
                                (conversation_id,)).fetchone()
        if row is None:
            self.conn.execute(
                "INSERT INTO conversations (id, title, history, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (conversation_id, title, payload, now, now))
        else:
            # 标题取首问、此后不随历史变化
            self.conn.execute(
                "UPDATE conversations SET history = ?, updated_at = ? WHERE id = ?",
                (payload, now, conversation_id))
        self.conn.commit()
        return True

    def delete(self, conversation_id: str) -> bool:
        cur = self.conn.execute("DELETE FROM conversations WHERE id = ?",
                                (conversation_id,))
        self.conn.commit()
        return cur.rowcount > 0
