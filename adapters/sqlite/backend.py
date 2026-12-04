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
