"""只读经营接口：后台概览页的数据来源。

与 `/changes` 一样全部写成 `async def` 且内部不 await——后端与 `/chat` 共用
一条 SQLite 连接，同步 handler 会被丢进线程池并发访问同一条连接。

这里只读，没有写路径；写操作仍然只能走 `/changes/{id}/approve|reject`。
"""

from fastapi import APIRouter, Request

__all__ = ["router"]

router = APIRouter(prefix="/api")


@router.get("/overview")
async def overview(request: Request):
    return request.app.state.backend.overview()


@router.get("/products")
async def products(request: Request, q: str = "", limit: int = 20, offset: int = 0):
    return request.app.state.backend.product_table(
        q.strip(), max(1, min(limit, 100)), max(0, offset))


@router.get("/sales/trend")
async def sales_trend(request: Request, days: int = 30):
    return request.app.state.backend.store_sales_trend(days)
