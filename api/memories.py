"""长期记忆的查看与删除接口。

写入只发生在对话工具 `save_memory` 里；这里刻意只有读与软删。
"""

from fastapi import APIRouter, HTTPException, Query, Request

__all__ = ["router"]

router = APIRouter(prefix="/api")


@router.get("/memories")
async def memories(request: Request, limit: int = Query(default=50, ge=1, le=200)):
    store = request.app.state.memory_store
    items = store.list_active(limit) if store is not None else []
    return {"items": [{"id": m.id, "content": m.content,
                       "category": m.category, "created_at": m.created_at}
                      for m in items]}


@router.delete("/memories/{memory_id}")
async def delete_memory(memory_id: str, request: Request):
    store = request.app.state.memory_store
    if store is None or not store.delete(memory_id):
        raise HTTPException(status_code=404, detail="记忆不存在")
    return {"id": memory_id, "deleted": True}
