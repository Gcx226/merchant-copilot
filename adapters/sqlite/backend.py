import json
import uuid
from datetime import date, datetime, timedelta, timezone

from adapters.sqlite.db import init_db
from adapters.sqlite.seed import ensure_seeded
from core.merchant_agent.errors import AlreadyDecided, ChangeNotFound
from core.merchant_agent.types import (AppliedChange, ChangeProposal, Product,
                                      SalesSummary, SalesTrend, StagedChange,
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

    # ── 只读经营视图：供后台概览页使用，不涉及任何写操作 ──
    def _latest_sale_date(self) -> str:
        return self.conn.execute("SELECT MAX(date) AS d FROM sales").fetchone()["d"]

    def _weekly_by_sku(self, latest: str) -> dict[str, tuple[int, int]]:
        """近 7 天与前 7 天销量，键为 SKU。窗口相对数据最新日算，不依赖系统时钟。"""
        end = date.fromisoformat(latest)
        cur_start = (end - timedelta(days=6)).isoformat()
        prev_start = (end - timedelta(days=13)).isoformat()
        prev_end = (end - timedelta(days=7)).isoformat()
        rows = self.conn.execute(
            "SELECT sku,"
            " SUM(CASE WHEN date >= ? THEN units ELSE 0 END) AS cur,"
            " SUM(CASE WHEN date >= ? AND date <= ? THEN units ELSE 0 END) AS prev"
            " FROM sales GROUP BY sku",
            (cur_start, prev_start, prev_end),
        ).fetchall()
        return {r["sku"]: (r["cur"], r["prev"]) for r in rows}

    def overview(self) -> dict:
        """概览页数据：全店 KPI、库存风险榜（断货优先）、高退货率清单。"""
        latest = self._latest_sale_date()
        start30 = (date.fromisoformat(latest) - timedelta(days=29)).isoformat()
        agg = self.conn.execute(
            "SELECT COALESCE(SUM(units),0) AS units, COALESCE(SUM(revenue),0) AS revenue,"
            " COALESCE(SUM(returns),0) AS returns FROM sales WHERE date >= ?", (start30,)
        ).fetchone()
        rate = min(agg["returns"] / agg["units"], 1.0) if agg["units"] else 0.0

        weekly = self._weekly_by_sku(latest)
        titles = {r["sku"]: r["title"]
                  for r in self.conn.execute("SELECT sku, title FROM products")}
        stock = {r["sku"]: r for r in self.conn.execute("SELECT * FROM stock")}

        risk = []
        for sku, (cur, prev) in weekly.items():
            st = stock.get(sku)
            if st is None or cur <= 0:
                continue
            avg_daily = cur / 7
            avail = st["on_hand"] - st["reserved"] + st["inbound"]
            days = round(avail / avg_daily, 1)
            if days < 14:
                risk_type = "stockout"
            elif days > 60:
                risk_type = "overstock"
            else:
                continue
            risk.append({
                "sku": sku, "title": titles.get(sku, sku), "risk_type": risk_type,
                "days_of_supply": days, "on_hand": st["on_hand"],
                "reserved": st["reserved"], "inbound": st["inbound"],
                "avg_daily_7d": round(avg_daily, 2),
                "change_7d_pct": round((cur - prev) / prev * 100, 1) if prev else None,
            })
        # 断货按天数升序（先救最急的），滞销按天数降序（先清最重的）
        risk.sort(key=lambda x: (x["risk_type"] != "stockout",
                                 x["days_of_supply"] if x["risk_type"] == "stockout"
                                 else -x["days_of_supply"]))

        high = []
        for r in self.conn.execute(
            "SELECT sku, SUM(units) AS units, SUM(returns) AS returns"
            " FROM sales WHERE date >= ? GROUP BY sku HAVING units > 0", (start30,)
        ).fetchall():
            hr = r["returns"] / r["units"]
            if hr > 0.10:
                high.append({"sku": r["sku"], "title": titles.get(r["sku"], r["sku"]),
                             "return_rate": round(hr, 3), "units_30d": r["units"]})
        high.sort(key=lambda x: -x["return_rate"])

        return {
            "kpis": {
                "sku_count": self.conn.execute(
                    "SELECT COUNT(*) AS c FROM products").fetchone()["c"],
                "units_30d": agg["units"],
                "revenue_30d": round(agg["revenue"], 2),
                "return_rate_30d": round(rate, 3),
                "latest_date": latest,
            },
            "risk_skus": risk,
            "high_return": high,
        }

    def product_table(self, query: str = "", limit: int = 20, offset: int = 0) -> dict:
        """商品明细（含库存与 30 天销售摘要），支持关键词与分页。"""
        latest = self._latest_sale_date()
        start30 = (date.fromisoformat(latest) - timedelta(days=29)).isoformat()
        where, args = "", []
        if query:
            where = " WHERE p.title LIKE ? OR p.sku LIKE ?"
            like = f"%{query}%"
            args = [like, like]
        total = self.conn.execute(
            "SELECT COUNT(*) AS c FROM products p" + where, args).fetchone()["c"]
        rows = self.conn.execute(
            "SELECT p.*, s.on_hand, s.reserved, s.inbound, s.lead_time_days,"
            " COALESCE(sa.units,0) AS units_30d, COALESCE(sa.revenue,0) AS revenue_30d,"
            " COALESCE(sa.returns,0) AS returns_30d"
            " FROM products p LEFT JOIN stock s ON s.sku = p.sku"
            " LEFT JOIN (SELECT sku, SUM(units) AS units, SUM(revenue) AS revenue,"
            "  SUM(returns) AS returns FROM sales WHERE date >= ? GROUP BY sku) sa"
            "  ON sa.sku = p.sku"
            + where + " ORDER BY p.sku LIMIT ? OFFSET ?",
            [start30] + args + [limit, offset],
        ).fetchall()
        weekly = self._weekly_by_sku(latest)
        items = []
        for r in rows:
            cur = weekly.get(r["sku"], (0, 0))[0]
            days = None
            if cur > 0 and r["on_hand"] is not None:
                avail = r["on_hand"] - r["reserved"] + r["inbound"]
                days = round(avail / (cur / 7), 1)
            items.append({
                "sku": r["sku"], "title": r["title"], "category": r["category"],
                "list_price": r["list_price"], "current_price": r["current_price"],
                "status": r["status"], "on_hand": r["on_hand"],
                "reserved": r["reserved"], "inbound": r["inbound"],
                "lead_time_days": r["lead_time_days"],
                "units_30d": r["units_30d"], "revenue_30d": round(r["revenue_30d"], 2),
                "return_rate": round(r["returns_30d"] / r["units_30d"], 3)
                if r["units_30d"] else 0.0,
                "days_of_supply": days,
            })
        return {"total": total, "items": items}

    def store_sales_trend(self, days: int = 30) -> dict:
        """全店按日销量/营收趋势；窗口按数据最新日回推。"""
        days = max(7, min(days, 90))
        latest = self._latest_sale_date()
        cutoff = (date.fromisoformat(latest) - timedelta(days=days - 1)).isoformat()
        rows = self.conn.execute(
            "SELECT date, SUM(units) AS units, SUM(revenue) AS revenue"
            " FROM sales WHERE date >= ? GROUP BY date ORDER BY date", (cutoff,)
        ).fetchall()
        return {
            "window_days": days,
            "latest_date": latest,
            "points": [{"date": r["date"], "units": r["units"],
                        "revenue": round(r["revenue"], 2)} for r in rows],
        }

    # 写侧：只落 changes 表，绝不改动 products/stock
    def stage_change(self, proposal: ChangeProposal) -> StagedChange:
        if self.get_product(proposal.sku) is None:
            raise LookupError(f"SKU 不存在: {proposal.sku}")
        change_id = uuid.uuid4().hex[:12]
        created = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            "INSERT INTO changes (id, kind, sku, payload, rationale, evidence,"
            " status, created_at, decided_at, decided_by, reject_reason)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (change_id, proposal.kind, proposal.sku,
             json.dumps(proposal.payload, ensure_ascii=False), proposal.rationale,
             json.dumps(proposal.evidence, ensure_ascii=False),
             "pending", created, None, None, None),
        )
        self.conn.commit()
        return StagedChange(id=change_id, proposal=proposal, status="pending", created_at=created)

    def get_change(self, change_id: str) -> StagedChange | None:
        row = self.conn.execute("SELECT * FROM changes WHERE id = ?", (change_id,)).fetchone()
        return self._change(row) if row else None

    def list_changes(self, status: str | None = None) -> list[StagedChange]:
        if status:
            rows = self.conn.execute(
                "SELECT * FROM changes WHERE status = ? ORDER BY created_at DESC", (status,)
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM changes ORDER BY created_at DESC").fetchall()
        return [self._change(r) for r in rows]

    def recent_price_changes(self, sku: str, hours: int = 24) -> int:
        """窗口内该 SKU 已生效的价格变更次数（防护栏频次校验用）。

        仅统计 kind = 'price' 的变更，通过 changes 表 join 判定类型与 SKU：
        audit_log 只提供「已生效」这一动作事实，不再用 detail LIKE 匹配 SKU，
        因此与 detail 的 JSON 分隔符格式解耦，活动（promo）审批也不占用本配额。
        created_at 与 Python isoformat 同格式，故 cutoff 在 Python 侧算好后按
        字符串比较，不依赖 SQLite 的 datetime('now')。
        """
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        row = self.conn.execute(
            "SELECT COUNT(*) FROM audit_log a JOIN changes c ON c.id = a.change_id"
            " WHERE a.action = 'applied' AND c.kind = 'price' AND c.sku = ?"
            " AND a.created_at >= ?",
            (sku, cutoff),
        ).fetchone()
        return row[0]

    # 决策侧：唯一会改动 products 的入口，只供审批 API 调用，绝不进工具注册表
    def _pending_change(self, change_id: str) -> StagedChange:
        """取变更并要求仍为 pending；未知 id / 已决策分别抛领域异常。"""
        change = self.get_change(change_id)
        if change is None:
            raise ChangeNotFound(f"变更不存在: {change_id}")
        if change.status != "pending":
            raise AlreadyDecided(f"变更已处理: {change.status}")
        return change

    def _audit(self, change_id: str, action: str, actor: str | None, detail: dict) -> None:
        self.conn.execute(
            "INSERT INTO audit_log (change_id, action, actor, detail, created_at) VALUES (?,?,?,?,?)",
            (change_id, action, actor, json.dumps(detail, ensure_ascii=False),
             datetime.now(timezone.utc).isoformat()),
        )

    def apply_change(self, change_id: str, approver: str) -> AppliedChange:
        """把 pending 变更置为 applied：价格类改商品价，活动类只落决策与审计。

        活动类不改商品表，因此 before/after 相同——审计与响应都不许声称发生了
        商品状态变更（那会是纯属虚构的前后值）。促销内容单独记在审计的
        `campaign` 键下，供事后核对批的是什么活动。

        护栏由审批 API 在调用前评估（本方法不再复核）。商品更新、状态更新与
        审计写入在同一事务内提交，任一步失败即整体回滚。
        """
        change = self._pending_change(change_id)
        product = self.get_product(change.proposal.sku)
        if product is None:
            raise ChangeNotFound(f"SKU 不存在: {change.proposal.sku}")

        before = {"current_price": product.current_price, "status": product.status}
        after = dict(before)
        if change.proposal.kind == "price":
            after["current_price"] = float(change.proposal.payload["new_price"])

        detail = {"sku": product.sku, "kind": change.proposal.kind,
                  "before": before, "after": after}
        if change.proposal.kind == "promo":
            detail["campaign"] = change.proposal.payload

        now = datetime.now(timezone.utc).isoformat()
        try:
            if change.proposal.kind == "price":
                self.conn.execute("UPDATE products SET current_price = ? WHERE sku = ?",
                                  (after["current_price"], product.sku))
            self.conn.execute(
                "UPDATE changes SET status='applied', decided_at=?, decided_by=? WHERE id=?",
                (now, approver, change_id))
            self._audit(change_id, "applied", approver, detail)
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        return AppliedChange(id=change_id, applied_at=now, before=before, after=after)

    def reject_change(self, change_id: str, approver: str, reason: str) -> StagedChange:
        """把 pending 变更置为 rejected：记录驳回人与原因，不改动商品。"""
        change = self._pending_change(change_id)
        now = datetime.now(timezone.utc).isoformat()
        try:
            self.conn.execute(
                "UPDATE changes SET status='rejected', decided_at=?, decided_by=?,"
                " reject_reason=? WHERE id=?",
                (now, approver, reason, change_id))
            self._audit(change_id, "rejected", approver,
                        {"sku": change.proposal.sku, "kind": change.proposal.kind,
                         "reason": reason})
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        return self.get_change(change_id)

    def record_guardrail_block(self, change_id: str, actor: str | None,
                               violations: list[dict]) -> None:
        """被护栏拦下的审批留痕：只写 audit_log，**不改** changes/products。

        拦截不是「什么也没发生」：变更仍为 pending，但必须能回答「谁在什么时候
        试图让一条违规提案生效、踩了哪几条规则」。因此复用 `_audit` 落一行
        `guardrail_blocked`（sku/kind 取自变更行，violations 为结构化违规清单）。
        `actor` 允许为空：留痕比身份更重要，别因为缺审批人而静默丢弃。
        """
        change = self.get_change(change_id)
        if change is None:
            raise ChangeNotFound(f"变更不存在: {change_id}")
        self._audit(change_id, "guardrail_blocked", actor,
                    {"sku": change.proposal.sku, "kind": change.proposal.kind,
                     "violations": violations})
        self.conn.commit()

    @staticmethod
    def _change(row) -> StagedChange:
        proposal = ChangeProposal(
            kind=row["kind"], sku=row["sku"],
            payload=json.loads(row["payload"]), rationale=row["rationale"],
            evidence=json.loads(row["evidence"]),
        )
        return StagedChange(
            id=row["id"], proposal=proposal, status=row["status"],
            created_at=row["created_at"], decided_at=row["decided_at"],
            decided_by=row["decided_by"], reject_reason=row["reject_reason"],
        )
