"""长期记忆的 SQLite 实现：与业务后端共用同一条连接（单进程 WAL）。"""

import uuid
from datetime import datetime, timezone

from core.merchant_agent.memory import Memory, normalize_content

__all__ = ["SqliteMemoryStore"]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SqliteMemoryStore:
    def __init__(self, conn):
        self.conn = conn

    def _row(self, row) -> Memory:
        return Memory(id=row["id"], content=row["content"],
                      category=row["category"], created_at=row["created_at"])

    def list_active(self, limit: int = 20) -> list[Memory]:
        rows = self.conn.execute(
            "SELECT id, content, category, created_at FROM memories "
            "WHERE deleted_at IS NULL ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (limit,)).fetchall()
        return [self._row(r) for r in rows]

    def save(self, content: str, category: str = "fact") -> tuple[Memory, bool]:
        norm = normalize_content(content)
        for row in self.conn.execute(
                "SELECT id, content, category, created_at FROM memories "
                "WHERE deleted_at IS NULL").fetchall():
            if normalize_content(row["content"]) == norm:
                return self._row(row), True
        memory = Memory(id=uuid.uuid4().hex, content=content.strip(),
                        category=category, created_at=_now())
        self.conn.execute(
            "INSERT INTO memories (id, content, category, created_at) VALUES (?, ?, ?, ?)",
            (memory.id, memory.content, memory.category, memory.created_at))
        self.conn.commit()
        return memory, False

    def delete(self, memory_id: str) -> bool:
        cur = self.conn.execute(
            "UPDATE memories SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL",
            (_now(), memory_id))
        self.conn.commit()
        return cur.rowcount > 0
