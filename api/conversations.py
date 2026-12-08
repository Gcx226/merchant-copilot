"""会话列表：摘要、历史回放与删除。

历史写入只发生在 `/chat` 一轮收尾时；这里负责读，以及删除时把在跑的那轮
「墓碑化」——否则它收尾补写历史会把刚删掉的会话又写回来。
"""

import json

from fastapi import APIRouter, HTTPException, Query, Request

__all__ = ["render_messages", "router"]

router = APIRouter(prefix="/api")


def _arguments(call: dict) -> dict:
    raw = (call.get("function") or {}).get("arguments")
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {}
    return raw if isinstance(raw, dict) else {}


def render_messages(history: list[dict]) -> list[dict]:
    """把 OpenAI 契约历史折叠成回放用的聊天项：一轮一个助手气泡。

    工具回复不单独展示；同轮多次 assistant（工具调用 + 最终作答）合并进
    同一个气泡，工具名与参数摘要挂在 `tools` 上。引用与提案卡不重放。
    """
    items: list[dict] = []
    current: dict | None = None
    for message in history:
        role = message.get("role")
        if role == "user":
            items.append({"role": "user", "text": message.get("content") or ""})
            current = None
        elif role == "assistant":
            if current is None:
                current = {"role": "assistant", "text": "", "tools": []}
                items.append(current)
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                current["tools"].append({
                    "name": function.get("name") or call.get("name") or "",
                    "arguments": _arguments(call),
                })
            content = message.get("content")
            if content:
                current["text"] = (f"{current['text']}\n\n{content}".strip()
                                   if current["text"] else content)
    return items


@router.get("/conversations")
async def conversations(request: Request, limit: int = Query(default=50, ge=1, le=200)):
    store = request.app.state.conversation_store
    items = store.list_summaries(limit) if store is not None else []
    return {"items": [{"id": c.id, "title": c.title,
                       "created_at": c.created_at, "updated_at": c.updated_at,
                       "message_count": c.message_count} for c in items]}


@router.get("/conversations/{conversation_id}")
async def conversation_detail(conversation_id: str, request: Request):
    store = request.app.state.conversation_store
    record = store.load(conversation_id) if store is not None else None
    if record is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"id": record["id"], "title": record["title"],
            "updated_at": record["updated_at"],
            "messages": render_messages(record["history"])}


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(conversation_id: str, request: Request):
    store = request.app.state.conversation_store
    if store is None or not store.delete(conversation_id):
        raise HTTPException(status_code=404, detail="会话不存在")
    state = request.app.state
    # 墓碑：在跑的那轮收尾时会再存一次历史，必须让它跳过这一条
    state.deleted_sessions.add(conversation_id)
    state.sessions.pop(conversation_id, None)
    state.busy.pop(conversation_id, None)
    state.turns.pop(conversation_id, None)
    return {"id": conversation_id, "deleted": True}
