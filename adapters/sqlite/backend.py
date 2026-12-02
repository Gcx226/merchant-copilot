from datetime import date, timedelta

from adapters.sqlite.db import init_db
from adapters.sqlite.seed import ensure_seeded
from core.merchant_agent.types import (Product, SalesSummary, SalesTrend,
                                      StockItem, TrendPoint)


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

    @staticmethod
    def _trend_point(row) -> TrendPoint:
        return TrendPoint(**{k: row[k] for k in ("date", "units", "revenue")})

    def _cutoff(self, window_days: int) -> str:
        return (date(2026, 12, 1) - timedelta(days=window_days - 1)).isoformat()

    def sales_summary(self, sku: str, window_days: int = 30) -> SalesSummary:
        if self.get_product(sku) is None:
            raise LookupError(f"SKU 不存在: {sku}")
        row = self.conn.execute(
            "SELECT COALESCE(SUM(units),0) AS units, COALESCE(SUM(revenue),0) AS revenue,"
            " COALESCE(SUM(returns),0) AS returns, COUNT(*) AS days"
            " FROM sales WHERE sku = ? AND date >= ?",
            (sku, self._cutoff(window_days)),
        ).fetchone()
        rate = row["returns"] / row["units"] if row["units"] else 0.0
        return SalesSummary(sku=sku, window_days=window_days, units_sold=row["units"],
                            revenue=round(row["revenue"], 2),
                            return_rate=round(min(rate, 1.0), 3))

    def sales_trend(self, sku: str, window_days: int = 30) -> SalesTrend:
        if self.get_product(sku) is None:
            raise LookupError(f"SKU 不存在: {sku}")
        rows = self.conn.execute(
            "SELECT date, units, revenue FROM sales WHERE sku = ? AND date >= ? ORDER BY date",
            (sku, self._cutoff(window_days)),
        ).fetchall()
        return SalesTrend(sku=sku, points=[self._trend_point(r) for r in rows])
