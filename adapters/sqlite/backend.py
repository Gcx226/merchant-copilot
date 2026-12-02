from adapters.sqlite.db import init_db
from adapters.sqlite.seed import ensure_seeded
from core.merchant_agent.types import Product, StockItem


class SQLiteMerchantBackend:
    def __init__(self, db_path: str = ":memory:"):
        self.conn = init_db(db_path)
        ensure_seeded(self.conn)

    def _product(self, row) -> Product:
        return Product(**{k: row[k] for k in ("sku", "title", "category", "list_price",
                                             "current_price", "currency", "status")})

    def get_product(self, sku: str) -> Product | None:
        row = self.conn.execute("SELECT * FROM products WHERE sku = ?", (sku,)).fetchone()
        return self._product(row) if row else None

    def list_products(self, query: str = "", limit: int = 20) -> list[Product]:
        if query:
            rows = self.conn.execute(
                "SELECT * FROM products WHERE title LIKE ? OR sku LIKE ? ORDER BY sku LIMIT ?",
                (f"%{query}%", f"%{query}%", limit),
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM products ORDER BY sku LIMIT ?", (limit,)).fetchall()
        return [self._product(r) for r in rows]

    def get_stock(self, skus: list[str]) -> list[StockItem]:
        if not skus:
            return []
        marks = ",".join("?" * len(skus))
        rows = self.conn.execute(f"SELECT * FROM stock WHERE sku IN ({marks})", skus).fetchall()
        return [StockItem(**dict(r)) for r in rows]
