# merchant-copilot Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 构建一个电商商家运营 Agent：查库存/经营数据、发现风险、拟调价促销方案，所有写操作经人工审批后生效。

**Architecture:** 自研 ReAct 循环（无 LangGraph），工具契约层用 Pydantic 校验并绑定 Backend 协议；写操作只写 pending 表，生效方法 `apply_change` 不进工具注册表，由审批 API 独占调用。

**Tech Stack:** Python 3.11+ / FastAPI / Pydantic v2 / SQLite (stdlib) / OpenAI 兼容客户端 (openai SDK) / pytest + pytest-asyncio / 原生 HTML+JS

**Spec:** `docs/superpowers/specs/2026-12-02-merchant-agent-design.md`

## Global Constraints

- Python 版本下限：3.11
- 模型接入统一走 OpenAI 兼容协议，配置项固定为 `OPENAI_BASE_URL` / `OPENAI_API_KEY` / `MERCHANT_LLM_MODEL`
- 护栏常量固定：`MIN_DISCOUNT_RATIO = 0.7`、`MAX_INCREASE_RATIO = 0.20`、`MAX_DAILY_PRICE_CHANGES = 2`、`MAX_PROMO_BUDGET = 5000.0`
- Agent 单轮最大步数：8
- 所有面向模型返回的错误使用结构化 JSON，不抛裸异常
- 所有用户可见文案与注释使用中文；代码标识符用英文
- 提交信息使用 `feat:` / `test:` / `chore:` 前缀

---

### Task 1: 项目骨架与依赖

**Files:**
- Create: `pyproject.toml`
- Create: `.env.example`
- Create: `.gitignore`
- Create: `conftest.py`
- Create: `core/__init__.py`, `core/merchant_agent/__init__.py`, `adapters/__init__.py`, `adapters/sqlite/__init__.py`, `api/__init__.py`, `tests/__init__.py`
- Test: `tests/test_smoke.py`

**Interfaces:**
- Produces: 可 import 的包 `core.merchant_agent`、`adapters.sqlite`、`api`

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_smoke.py
def test_package_importable():
    import core.merchant_agent  # noqa: F401
    import adapters.sqlite  # noqa: F401
    import api  # noqa: F401
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_smoke.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'core'`

- [ ] **Step 3: 创建骨架文件**

```toml
# pyproject.toml
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "merchant-copilot"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = [
  "fastapi>=0.115",
  "uvicorn[standard]>=0.30",
  "openai>=1.50",
  "pydantic>=2.7",
  "pyyaml>=6.0",
]

[project.optional-dependencies]
dev = ["pytest>=8.0", "pytest-asyncio>=0.23", "httpx>=0.27"]

[tool.setuptools.packages.find]
include = ["core*", "adapters*", "api*"]

[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["tests"]
```

```
# .env.example
OPENAI_BASE_URL=https://api.deepseek.com
OPENAI_API_KEY=sk-your-key
MERCHANT_LLM_MODEL=deepseek-chat
MERCHANT_DB_PATH=data/merchant.db
```

```
# .gitignore
.venv/
__pycache__/
*.pyc
.env
data/
.pytest_cache/
```

```python
# conftest.py
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
```

上述五个包目录的 `__init__.py` 与 `tests/__init__.py` 均为空文件。

- [ ] **Step 4: 安装并运行测试**

Run:
```bash
git init
python -m venv .venv
.venv/Scripts/pip install -e ".[dev]"
.venv/Scripts/pytest tests/test_smoke.py -v
```
Expected: PASS（1 passed）

- [ ] **Step 5: 提交**

```bash
git add pyproject.toml .env.example .gitignore conftest.py core adapters api tests
git commit -m "chore: 项目骨架与依赖"
```

---

### Task 2: 领域模型 `types.py`

**Files:**
- Create: `core/merchant_agent/types.py`
- Test: `tests/test_types.py`

**Interfaces:**
- Produces: `Product`, `StockItem`, `SalesSummary`, `TrendPoint`, `SalesTrend`, `ChangeProposal`, `StagedChange`, `AppliedChange`

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_types.py
import pytest
from pydantic import ValidationError
from core.merchant_agent.types import ChangeProposal, StagedChange
from datetime import datetime, timezone


def test_proposal_requires_rationale_and_evidence():
    with pytest.raises(ValidationError):
        ChangeProposal(kind="price", sku="SKU-001", payload={"new_price": 99}, rationale="  ", evidence=["x"])
    with pytest.raises(ValidationError):
        ChangeProposal(kind="price", sku="SKU-001", payload={"new_price": 99}, rationale="库存高", evidence=[])


def test_proposal_rejects_unknown_kind():
    with pytest.raises(ValidationError):
        ChangeProposal(kind="coupon", sku="SKU-001", payload={}, rationale="x", evidence=["e"])


def test_staged_change_defaults_to_pending():
    p = ChangeProposal(kind="price", sku="SKU-001", payload={"new_price": 99}, rationale="x", evidence=["e"])
    s = StagedChange(id="c1", proposal=p, created_at=datetime.now(timezone.utc))
    assert s.status == "pending"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_types.py -v`
Expected: FAIL — `ModuleNotFoundError` / cannot import `core.merchant_agent.types`

- [ ] **Step 3: 实现模型**

```python
# core/merchant_agent/types.py
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class Product(BaseModel):
    sku: str
    title: str
    category: str
    list_price: float
    current_price: float
    currency: str = "CNY"
    status: Literal["on_sale", "off_shelf"] = "on_sale"


class StockItem(BaseModel):
    sku: str
    on_hand: int
    reserved: int
    inbound: int
    lead_time_days: int
    updated_at: datetime


class SalesSummary(BaseModel):
    sku: str
    window_days: int
    units_sold: int
    revenue: float
    return_rate: float


class TrendPoint(BaseModel):
    date: str
    units: int
    revenue: float


class SalesTrend(BaseModel):
    sku: str
    points: list[TrendPoint]


class ChangeProposal(BaseModel):
    kind: Literal["price", "promo"]
    sku: str
    payload: dict
    rationale: str
    evidence: list[str] = Field(min_length=1)

    @field_validator("rationale")
    @classmethod
    def rationale_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("rationale 不能为空")
        return v


class StagedChange(BaseModel):
    id: str
    proposal: ChangeProposal
    status: Literal["pending", "approved", "rejected", "applied"] = "pending"
    created_at: datetime
    decided_at: datetime | None = None
    decided_by: str | None = None
    reject_reason: str | None = None


class AppliedChange(BaseModel):
    id: str
    applied_at: datetime
    before: dict
    after: dict
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_types.py -v`
Expected: 3 passed

- [ ] **Step 5: 提交**

```bash
git add core/merchant_agent/types.py tests/test_types.py
git commit -m "feat: 领域模型与变更提案校验"
```

---

### Task 3: SQLite schema 与种子数据

**Files:**
- Create: `adapters/sqlite/schema.sql`
- Create: `adapters/sqlite/db.py`
- Create: `adapters/sqlite/seed.py`
- Test: `tests/test_seed.py`

**Interfaces:**
- Produces: `init_db(db_path: str) -> sqlite3.Connection`、`ensure_seeded(conn: sqlite3.Connection) -> None`
- 表结构：`products(sku, title, category, list_price, current_price, currency, status)`、`stock(...)`、`sales(sku, date, units, revenue, returns)`、`changes(...)`、`audit_log(id, change_id, action, actor, detail, created_at)`

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_seed.py
import sqlite3
from adapters.sqlite.db import init_db
from adapters.sqlite.seed import ensure_seeded


def test_seed_creates_30_skus_and_sales():
    conn = init_db(":memory:")
    ensure_seeded(conn)
    assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 30
    assert conn.execute("SELECT COUNT(*) FROM stock").fetchone()[0] == 30
    assert conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0] == 30 * 30


def test_seed_is_idempotent():
    conn = init_db(":memory:")
    ensure_seeded(conn)
    ensure_seeded(conn)
    assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 30


def test_sku_012_is_low_stock_high_sales():
    conn = init_db(":memory:")
    ensure_seeded(conn)
    on_hand = conn.execute("SELECT on_hand FROM stock WHERE sku='SKU-012'").fetchone()[0]
    units = conn.execute("SELECT SUM(units) FROM sales WHERE sku='SKU-012'").fetchone()[0]
    assert on_hand < 60
    assert units > 200
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_seed.py -v`
Expected: FAIL — `ModuleNotFoundError: adapters.sqlite.db`

- [ ] **Step 3: 实现 schema 与种子**

```sql
-- adapters/sqlite/schema.sql
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS products (
  sku TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  category TEXT NOT NULL,
  list_price REAL NOT NULL,
  current_price REAL NOT NULL,
  currency TEXT NOT NULL DEFAULT 'CNY',
  status TEXT NOT NULL DEFAULT 'on_sale'
);

CREATE TABLE IF NOT EXISTS stock (
  sku TEXT PRIMARY KEY REFERENCES products(sku),
  on_hand INTEGER NOT NULL,
  reserved INTEGER NOT NULL DEFAULT 0,
  inbound INTEGER NOT NULL DEFAULT 0,
  lead_time_days INTEGER NOT NULL DEFAULT 7,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sales (
  sku TEXT NOT NULL REFERENCES products(sku),
  date TEXT NOT NULL,
  units INTEGER NOT NULL,
  revenue REAL NOT NULL,
  returns INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (sku, date)
);

CREATE TABLE IF NOT EXISTS changes (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  sku TEXT NOT NULL,
  payload TEXT NOT NULL,
  rationale TEXT NOT NULL,
  evidence TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  created_at TEXT NOT NULL,
  decided_at TEXT,
  decided_by TEXT,
  reject_reason TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  change_id TEXT,
  action TEXT NOT NULL,
  actor TEXT,
  detail TEXT NOT NULL,
  created_at TEXT NOT NULL
);
```

```python
# adapters/sqlite/db.py
import sqlite3
from pathlib import Path

SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def init_db(db_path: str) -> sqlite3.Connection:
    if db_path != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    conn.commit()
    return conn
```

```python
# adapters/sqlite/seed.py
import random
import sqlite3
from datetime import date, timedelta

CATEGORIES = ["户外装备", "厨房家电", "个护美妆"]
NOUNS = ["帐篷", "睡袋", "炉具", "水壶", "头灯", "登山杖", "防潮垫", "保温杯",
         "电煮锅", "空气炸锅", "破壁机", "电水壶", "咖啡机", "养生壶", "打蛋器",
         "精华液", "面霜", "洁面乳", "防晒霜", "面膜", "唇膏", "眼霜", "爽肤水",
         "洗发水", "护发素", "沐浴露", "身体乳", "牙膏", "剃须刀", "梳子"]


def ensure_seeded(conn: sqlite3.Connection) -> None:
    if conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] > 0:
        return
    rng = random.Random(42)
    today = date(2026, 12, 1)
    for i in range(1, 31):
        sku = f"SKU-{i:03d}"
        category = CATEGORIES[(i - 1) // 10]
        list_price = round(rng.uniform(39, 1299), 2)
        current_price = list_price
        conn.execute(
            "INSERT INTO products VALUES (?,?,?,?,?,?,?)",
            (sku, f"{category}·{NOUNS[i - 1]}", category, list_price, current_price, "CNY", "on_sale"),
        )
        on_hand = rng.randint(80, 400)
        if sku == "SKU-012":
            on_hand = 48
        conn.execute(
            "INSERT INTO stock VALUES (?,?,?,?,?,?)",
            (sku, on_hand, rng.randint(0, 10), rng.randint(0, 50), rng.randint(3, 21),
             f"{today.isoformat()}T00:00:00+00:00"),
        )
        for d in range(30):
            day = today - timedelta(days=d)
            units = rng.randint(0, 12)
            if sku == "SKU-012" and d < 10:
                units = rng.randint(18, 26)
            conn.execute(
                "INSERT INTO sales VALUES (?,?,?,?,?)",
                (sku, day.isoformat(), units, round(units * list_price * 0.9, 2), rng.randint(0, 2)),
            )
    conn.commit()
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_seed.py -v`
Expected: 3 passed

- [ ] **Step 5: 提交**

```bash
git add adapters/sqlite tests/test_seed.py
git commit -m "feat: SQLite schema 与确定性种子数据"
```

---

### Task 4: 只读 Backend —— 商品与库存

**Files:**
- Create: `core/merchant_agent/backend.py`
- Create: `adapters/sqlite/backend.py`
- Test: `tests/test_backend_catalog.py`

**Interfaces:**
- Produces: `MerchantBackend`（Protocol，含 5 个只读方法）、`SQLiteMerchantBackend(db_path: str)`
- `get_product(sku: str) -> Product | None`、`list_products(query: str, limit: int = 20) -> list[Product]`、`get_stock(skus: list[str]) -> list[StockItem]`

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_backend_catalog.py
from adapters.sqlite.backend import SQLiteMerchantBackend


def make_backend():
    return SQLiteMerchantBackend(":memory:")


def test_get_product_returns_none_for_unknown():
    assert make_backend().get_product("SKU-999") is None


def test_list_products_filters_by_query():
    b = make_backend()
    assert len(b.list_products("")) == 20
    hits = b.list_products("帐篷")
    assert len(hits) == 1 and "帐篷" in hits[0].title


def test_get_stock_returns_only_requested_skus():
    b = make_backend()
    items = b.get_stock(["SKU-001", "SKU-012", "SKU-999"])
    assert [i.sku for i in items] == ["SKU-001", "SKU-012"]
    assert items[1].on_hand == 48
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_backend_catalog.py -v`
Expected: FAIL — `ModuleNotFoundError: adapters.sqlite.backend`

- [ ] **Step 3: 实现协议与只读方法**

```python
# core/merchant_agent/backend.py
from typing import Protocol

from .types import (AppliedChange, ChangeProposal, Product, SalesSummary,
                    SalesTrend, StagedChange, StockItem)


class MerchantBackend(Protocol):
    # 只读：可暴露给模型
    def get_product(self, sku: str) -> Product | None: ...
    def list_products(self, query: str = "", limit: int = 20) -> list[Product]: ...
    def get_stock(self, skus: list[str]) -> list[StockItem]: ...
    def sales_summary(self, sku: str, window_days: int = 30) -> SalesSummary: ...
    def sales_trend(self, sku: str, window_days: int = 30) -> SalesTrend: ...

    # 写：不进工具注册表
    def stage_change(self, proposal: ChangeProposal) -> StagedChange: ...
    def apply_change(self, change_id: str, approver: str) -> AppliedChange: ...
    def reject_change(self, change_id: str, approver: str, reason: str) -> StagedChange: ...

    def get_change(self, change_id: str) -> StagedChange | None: ...
    def list_changes(self, status: str | None = None) -> list[StagedChange]: ...
    def recent_price_changes(self, sku: str, hours: int = 24) -> int: ...
```

```python
# adapters/sqlite/backend.py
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
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_backend_catalog.py -v`
Expected: 3 passed

- [ ] **Step 5: 提交**

```bash
git add core/merchant_agent/backend.py adapters/sqlite/backend.py tests/test_backend_catalog.py
git commit -m "feat: Backend 协议与商品库存只读查询"
```

---

### Task 5: 只读 Backend —— 销售汇总与趋势

**Files:**
- Modify: `adapters/sqlite/backend.py`
- Test: `tests/test_backend_sales.py`

**Interfaces:**
- Consumes: `SQLiteMerchantBackend`
- Produces: `sales_summary(sku, window_days=30) -> SalesSummary`、`sales_trend(sku, window_days=30) -> SalesTrend`

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_backend_sales.py
import pytest
from adapters.sqlite.backend import SQLiteMerchantBackend


def test_sales_summary_window_and_math():
    b = SQLiteMerchantBackend(":memory:")
    s7 = b.sales_summary("SKU-012", 7)
    s30 = b.sales_summary("SKU-012", 30)
    assert s7.window_days == 7
    assert 0 <= s7.return_rate <= 1
    assert s30.units_sold > s7.units_sold


def test_sales_trend_returns_ordered_points():
    b = SQLiteMerchantBackend(":memory:")
    t = b.sales_trend("SKU-001", 14)
    assert len(t.points) == 14
    assert t.points == sorted(t.points, key=lambda p: p.date)


def test_unknown_sku_raises_lookup_error():
    b = SQLiteMerchantBackend(":memory:")
    with pytest.raises(LookupError):
        b.sales_summary("SKU-999", 7)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_backend_sales.py -v`
Expected: FAIL — `AttributeError: 'SQLiteMerchantBackend' object has no attribute 'sales_summary'`

- [ ] **Step 3: 实现销售查询**

```python
# 追加到 adapters/sqlite/backend.py 顶部 import 区
from datetime import date, timedelta

from core.merchant_agent.types import (Product, SalesSummary, SalesTrend,
                                       StockItem, TrendPoint)


# 追加到 SQLiteMerchantBackend 类内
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
                            revenue=round(row["revenue"], 2), return_rate=round(min(rate, 1.0), 3))

    def sales_trend(self, sku: str, window_days: int = 30) -> SalesTrend:
        if self.get_product(sku) is None:
            raise LookupError(f"SKU 不存在: {sku}")
        rows = self.conn.execute(
            "SELECT date, units, revenue FROM sales WHERE sku = ? AND date >= ? ORDER BY date",
            (sku, self._cutoff(window_days)),
        ).fetchall()
        return SalesTrend(sku=sku, points=[TrendPoint(**dict(r)) for r in rows])
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_backend_sales.py -v`
Expected: 3 passed

- [ ] **Step 5: 提交**

```bash
git add adapters/sqlite/backend.py tests/test_backend_sales.py
git commit -m "feat: 销售汇总与趋势查询"
```

---

### Task 6: 暂存变更 `stage_change`

**Files:**
- Modify: `adapters/sqlite/backend.py`
- Create: `core/merchant_agent/errors.py`
- Test: `tests/test_stage_change.py`

**Interfaces:**
- Produces: `stage_change(proposal) -> StagedChange`（只写 changes 表）、`get_change(change_id) -> StagedChange | None`、`list_changes(status=None) -> list[StagedChange]`

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_stage_change.py
from adapters.sqlite.backend import SQLiteMerchantBackend
from core.merchant_agent.types import ChangeProposal


def proposal(new_price=99.0):
    return ChangeProposal(kind="price", sku="SKU-001", payload={"new_price": new_price},
                          rationale="库存 62 天", evidence=["on_hand=380", "近30天销量=41"])


def test_stage_creates_pending_without_mutating_product():
    b = SQLiteMerchantBackend(":memory:")
    before = b.get_product("SKU-001").current_price
    staged = b.stage_change(proposal())
    assert staged.status == "pending" and staged.id
    assert b.get_product("SKU-001").current_price == before
    assert b.get_change(staged.id).status == "pending"


def test_list_changes_filters_by_status():
    b = SQLiteMerchantBackend(":memory:")
    b.stage_change(proposal())
    assert len(b.list_changes("pending")) == 1
    assert len(b.list_changes("applied")) == 0
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_stage_change.py -v`
Expected: FAIL — `AttributeError: ... 'stage_change'`

- [ ] **Step 3: 实现暂存**

```python
# core/merchant_agent/errors.py
class ChangeNotFound(LookupError):
    pass


class AlreadyDecided(RuntimeError):
    pass
```

```python
# 追加到 adapters/sqlite/backend.py import 区
import json
import uuid
from datetime import datetime, timezone

from core.merchant_agent.types import ChangeProposal, StagedChange


# 追加到 SQLiteMerchantBackend 类内
    def stage_change(self, proposal: ChangeProposal) -> StagedChange:
        change_id = uuid.uuid4().hex[:12]
        created = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            "INSERT INTO changes VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (change_id, proposal.kind, proposal.sku,
             json.dumps(proposal.payload, ensure_ascii=False), proposal.rationale,
             json.dumps(proposal.evidence, ensure_ascii=False),
             "pending", created, None, None, None),
        )
        self.conn.commit()
        return StagedChange(id=change_id, proposal=proposal, created_at=created)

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

    def _change(self, row) -> StagedChange:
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
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_stage_change.py -v`
Expected: 2 passed

- [ ] **Step 5: 提交**

```bash
git add adapters/sqlite/backend.py core/merchant_agent/errors.py tests/test_stage_change.py
git commit -m "feat: 变更暂存（pending 表）与查询"
```

---

### Task 7: 审批护栏

**Files:**
- Create: `core/merchant_agent/guardrails.py`
- Modify: `adapters/sqlite/backend.py`（新增 `recent_price_changes`）
- Test: `tests/test_guardrails.py`

**Interfaces:**
- Produces: `check_guardrails(proposal: ChangeProposal, product: Product, recent_price_changes_24h: int) -> list[Violation]`（纯函数）、`Violation` 模型
- 常量：`MIN_DISCOUNT_RATIO=0.7`、`MAX_INCREASE_RATIO=0.20`、`MAX_DAILY_PRICE_CHANGES=2`、`MAX_PROMO_BUDGET=5000.0`

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_guardrails.py
from core.merchant_agent.guardrails import check_guardrails
from core.merchant_agent.types import ChangeProposal, Product

PRODUCT = Product(sku="SKU-001", title="帐篷", category="户外", list_price=100.0,
                  current_price=100.0)


def price_proposal(new_price):
    return ChangeProposal(kind="price", sku="SKU-001", payload={"new_price": new_price},
                          rationale="测试", evidence=["e"])


def test_discount_floor():
    v = check_guardrails(price_proposal(60.0), PRODUCT, 0)
    assert [x.rule for x in v] == ["min_discount"]


def test_increase_cap_uses_current_price():
    p = PRODUCT.model_copy(update={"current_price": 100.0})
    assert check_guardrails(price_proposal(130.0), p, 0)[0].rule == "max_increase"
    assert check_guardrails(price_proposal(119.0), p, 0) == []


def test_daily_change_cap():
    v = check_guardrails(price_proposal(95.0), PRODUCT, 2)
    assert [x.rule for x in v] == ["max_daily_price_changes"]


def test_promo_budget_cap():
    promo = ChangeProposal(kind="promo", sku="SKU-001", payload={"budget": 6000},
                           rationale="大促", evidence=["e"])
    assert [x.rule for x in check_guardrails(promo, PRODUCT, 0)] == ["max_promo_budget"]
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_guardrails.py -v`
Expected: FAIL — `ModuleNotFoundError: core.merchant_agent.guardrails`

- [ ] **Step 3: 实现护栏与计数接口**

```python
# core/merchant_agent/guardrails.py
from pydantic import BaseModel

from .types import ChangeProposal, Product

MIN_DISCOUNT_RATIO = 0.7
MAX_INCREASE_RATIO = 0.20
MAX_DAILY_PRICE_CHANGES = 2
MAX_PROMO_BUDGET = 5000.0


class Violation(BaseModel):
    rule: str
    message: str
    limit: float | int | None = None
    actual: float | int | None = None


def check_guardrails(proposal: ChangeProposal, product: Product,
                     recent_price_changes_24h: int) -> list[Violation]:
    out: list[Violation] = []
    if proposal.kind == "price":
        new_price = float(proposal.payload.get("new_price", 0))
        if new_price <= 0:
            out.append(Violation(rule="invalid_price", message="新价格必须为正数"))
            return out
        if new_price < product.list_price * MIN_DISCOUNT_RATIO:
            out.append(Violation(
                rule="min_discount",
                message=f"折扣低于 {MIN_DISCOUNT_RATIO:.0%}（最低 {product.list_price * MIN_DISCOUNT_RATIO:.2f} 元）",
                limit=round(product.list_price * MIN_DISCOUNT_RATIO, 2), actual=new_price))
        if product.current_price and new_price > product.current_price * (1 + MAX_INCREASE_RATIO):
            out.append(Violation(
                rule="max_increase",
                message=f"单次涨幅超过 {MAX_INCREASE_RATIO:.0%}（上限 {product.current_price * (1 + MAX_INCREASE_RATIO):.2f} 元）",
                limit=round(product.current_price * (1 + MAX_INCREASE_RATIO), 2), actual=new_price))
        if recent_price_changes_24h >= MAX_DAILY_PRICE_CHANGES:
            out.append(Violation(
                rule="max_daily_price_changes",
                message=f"24 小时内价格变更已达上限 {MAX_DAILY_PRICE_CHANGES} 次",
                limit=MAX_DAILY_PRICE_CHANGES, actual=recent_price_changes_24h))
    elif proposal.kind == "promo":
        budget = float(proposal.payload.get("budget", 0))
        if budget > MAX_PROMO_BUDGET:
            out.append(Violation(
                rule="max_promo_budget",
                message=f"活动预算超过上限 {MAX_PROMO_BUDGET:.0f} 元",
                limit=MAX_PROMO_BUDGET, actual=budget))
    return out
```

```python
# 追加到 adapters/sqlite/backend.py 类内
    def recent_price_changes(self, sku: str, hours: int = 24) -> int:
        # audit_log.created_at 与 Python isoformat 同格式，可直接按字符串比较
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        row = self.conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action = 'applied'"
            " AND detail LIKE ? AND created_at >= ?",
            (f'%"sku": "{sku}"%', cutoff),
        ).fetchone()
        return row[0]
```

> 注意：`audit_log.detail` 写入时必须用 `json.dumps({"sku": ...}, ensure_ascii=False)`，其中 `": "` 分隔符要与上面的 LIKE 模式一致（Task 8 实现时会固定该格式）。

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_guardrails.py -v`
Expected: 4 passed

- [ ] **Step 5: 提交**

```bash
git add core/merchant_agent/guardrails.py adapters/sqlite/backend.py tests/test_guardrails.py
git commit -m "feat: 审批护栏（折扣/涨幅/频次/预算）"
```

---

### Task 8: 变更生效与审计

**Files:**
- Modify: `adapters/sqlite/backend.py`
- Test: `tests/test_apply_change.py`

**Interfaces:**
- Consumes: `get_change`、`recent_price_changes`、`errors.AlreadyDecided`
- Produces: `apply_change(change_id, approver) -> AppliedChange`、`reject_change(change_id, approver, reason) -> StagedChange`
- 保证：非 pending 抛 `AlreadyDecided`；audit_log 的 detail 固定为 `json.dumps({"sku": sku}, ensure_ascii=False)` 加上变更前后值

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_apply_change.py
import pytest
from adapters.sqlite.backend import SQLiteMerchantBackend
from core.merchant_agent.errors import AlreadyDecided, ChangeNotFound
from core.merchant_agent.types import ChangeProposal


def make():
    b = SQLiteMerchantBackend(":memory:")
    p = b.get_product("SKU-001")
    staged = b.stage_change(ChangeProposal(
        kind="price", sku="SKU-001", payload={"new_price": round(p.list_price * 0.9, 2)},
        rationale="库存高", evidence=["on_hand=380"]))
    return b, p, staged


def test_apply_updates_price_and_logs_audit():
    b, p, staged = make()
    applied = b.apply_change(staged.id, "ops@acme")
    assert applied.before["current_price"] == p.current_price
    assert b.get_product("SKU-001").current_price == applied.after["current_price"]
    assert b.get_change(staged.id).status == "applied"
    assert b.conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='applied'").fetchone()[0] == 1


def test_apply_is_idempotent():
    b, _, staged = make()
    b.apply_change(staged.id, "ops@acme")
    with pytest.raises(AlreadyDecided):
        b.apply_change(staged.id, "ops@acme")


def test_reject_sets_reason_and_keeps_price():
    b, p, staged = make()
    b.reject_change(staged.id, "ops@acme", "毛利不足")
    c = b.get_change(staged.id)
    assert c.status == "rejected" and c.reject_reason == "毛利不足"
    assert b.get_product("SKU-001").current_price == p.current_price


def test_apply_unknown_change_raises():
    b = SQLiteMerchantBackend(":memory:")
    with pytest.raises(ChangeNotFound):
        b.apply_change("nope", "ops@acme")
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_apply_change.py -v`
Expected: FAIL — `AttributeError: ... 'apply_change'`

- [ ] **Step 3: 实现生效与拒绝**

```python
# 追加到 adapters/sqlite/backend.py import 区
from core.merchant_agent.errors import AlreadyDecided, ChangeNotFound
from core.merchant_agent.types import AppliedChange


# 追加到 SQLiteMerchantBackend 类内
    def _audit(self, change_id: str, action: str, actor: str | None, detail: dict) -> None:
        self.conn.execute(
            "INSERT INTO audit_log (change_id, action, actor, detail, created_at) VALUES (?,?,?,?,?)",
            (change_id, action, actor, json.dumps(detail, ensure_ascii=False),
             datetime.now(timezone.utc).isoformat()),
        )

    def apply_change(self, change_id: str, approver: str) -> AppliedChange:
        change = self.get_change(change_id)
        if change is None:
            raise ChangeNotFound(f"变更不存在: {change_id}")
        if change.status != "pending":
            raise AlreadyDecided(f"变更已处理: {change.status}")
        product = self.get_product(change.proposal.sku)
        if product is None:
            raise ChangeNotFound(f"SKU 不存在: {change.proposal.sku}")

        before = {"current_price": product.current_price, "status": product.status}
        after = dict(before)
        if change.proposal.kind == "price":
            after["current_price"] = float(change.proposal.payload["new_price"])
            self.conn.execute("UPDATE products SET current_price = ? WHERE sku = ?",
                              (after["current_price"], product.sku))
        elif change.proposal.kind == "promo":
            after["status"] = "on_sale"

        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            "UPDATE changes SET status='applied', decided_at=?, decided_by=? WHERE id=?",
            (now, approver, change_id))
        self._audit(change_id, "applied", approver,
                    {"sku": product.sku, "before": before, "after": after})
        self.conn.commit()
        return AppliedChange(id=change_id, applied_at=now, before=before, after=after)

    def reject_change(self, change_id: str, approver: str, reason: str) -> StagedChange:
        change = self.get_change(change_id)
        if change is None:
            raise ChangeNotFound(f"变更不存在: {change_id}")
        if change.status != "pending":
            raise AlreadyDecided(f"变更已处理: {change.status}")
        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            "UPDATE changes SET status='rejected', decided_at=?, decided_by=?, reject_reason=? WHERE id=?",
            (now, approver, reason, change_id))
        self._audit(change_id, "rejected", approver,
                    {"sku": change.proposal.sku, "reason": reason})
        self.conn.commit()
        return self.get_change(change_id)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_apply_change.py -v`
Expected: 4 passed

- [ ] **Step 5: 提交**

```bash
git add adapters/sqlite/backend.py tests/test_apply_change.py
git commit -m "feat: 变更生效、拒绝与审计日志"
```

---

### Task 9: 工具契约 `tools.py`

**Files:**
- Create: `core/merchant_agent/tools.py`
- Test: `tests/test_tools.py`

**Interfaces:**
- Consumes: `MerchantBackend`
- Produces: `TOOLS: dict[str, ToolSpec]`、`TOOL_SCHEMAS: list[dict]`、`dispatch_tool(name: str, args: dict, backend) -> dict`
- 工具名固定：`list_products`、`get_stock`、`sales_summary`、`sales_trend`、`propose_price_change`、`propose_promo_campaign`

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_tools.py
import pytest
from adapters.sqlite.backend import SQLiteMerchantBackend
from core.merchant_agent.tools import TOOLS, TOOL_SCHEMAS, dispatch_tool


class SpyBackend(SQLiteMerchantBackend):
    def apply_change(self, *a, **k):
        raise AssertionError("工具不得触碰 apply_change")


def test_registry_excludes_write_effect_tools():
    assert "apply_change" not in TOOLS
    assert set(TOOLS) == {"list_products", "get_stock", "sales_summary",
                          "sales_trend", "propose_price_change", "propose_promo_campaign"}
    assert len(TOOL_SCHEMAS) == 6


def test_invalid_arguments_return_structured_error():
    r = dispatch_tool("sales_summary", {"sku": "SKU-001", "window_days": -1}, SpyBackend(":memory:"))
    assert r["error"] == "invalid_argument" and "window_days" in r["field"]


def test_unknown_tool_lists_available():
    r = dispatch_tool("drop_table", {}, SpyBackend(":memory:"))
    assert r["error"] == "unknown_tool" and "list_products" in r["message"]


def test_read_tool_returns_json_safe_data():
    r = dispatch_tool("get_stock", {"skus": ["SKU-001"]}, SpyBackend(":memory:"))
    assert r["items"][0]["sku"] == "SKU-001"


def test_propose_price_change_stages_pending():
    b = SpyBackend(":memory:")
    r = dispatch_tool("propose_price_change", {
        "sku": "SKU-001", "new_price": 0.9 * b.get_product("SKU-001").list_price,
        "rationale": "库存高", "evidence": ["on_hand=380"]}, b)
    assert r["status"] == "pending" and r["change_id"]
    assert "待人工审批" in r["summary"]
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_tools.py -v`
Expected: FAIL — `ModuleNotFoundError: core.merchant_agent.tools`

- [ ] **Step 3: 实现工具契约**

```python
# core/merchant_agent/tools.py
from dataclasses import dataclass
from typing import Callable

from pydantic import BaseModel, Field, ValidationError

from .backend import MerchantBackend
from .types import ChangeProposal


class ListProductsArgs(BaseModel):
    query: str = ""
    limit: int = Field(default=10, ge=1, le=50)


class GetStockArgs(BaseModel):
    skus: list[str] = Field(min_length=1, max_length=20)


class SalesArgs(BaseModel):
    sku: str
    window_days: int = Field(default=30, ge=1, le=90)


class PriceChangeArgs(BaseModel):
    sku: str
    new_price: float = Field(gt=0)
    rationale: str = Field(min_length=1)
    evidence: list[str] = Field(min_length=1)


class PromoArgs(BaseModel):
    sku: str
    budget: float = Field(gt=0)
    duration_days: int = Field(default=3, ge=1, le=30)
    rationale: str = Field(min_length=1)
    evidence: list[str] = Field(min_length=1)


@dataclass
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable


def _list_products(a: ListProductsArgs, b: MerchantBackend) -> dict:
    return {"items": [p.model_dump() for p in b.list_products(a.query, a.limit)]}


def _get_stock(a: GetStockArgs, b: MerchantBackend) -> dict:
    return {"items": [s.model_dump(mode="json") for s in b.get_stock(a.skus)]}


def _sales_summary(a: SalesArgs, b: MerchantBackend) -> dict:
    return {"summary": b.sales_summary(a.sku, a.window_days).model_dump()}


def _sales_trend(a: SalesArgs, b: MerchantBackend) -> dict:
    return {"trend": b.sales_trend(a.sku, a.window_days).model_dump()}


def _propose_price_change(a: PriceChangeArgs, b: MerchantBackend) -> dict:
    product = b.get_product(a.sku)
    if product is None:
        raise LookupError(f"SKU 不存在: {a.sku}")
    staged = b.stage_change(ChangeProposal(
        kind="price", sku=a.sku, payload={"new_price": a.new_price},
        rationale=a.rationale, evidence=a.evidence))
    pct = (a.new_price - product.current_price) / product.current_price * 100
    return {"change_id": staged.id, "status": "pending",
            "summary": f"{a.sku} 价格由 {product.current_price} 调整为 {a.new_price}"
                       f"（{pct:+.1f}%），理由：{a.rationale}。该变更待人工审批，未生效。"}


def _propose_promo_campaign(a: PromoArgs, b: MerchantBackend) -> dict:
    staged = b.stage_change(ChangeProposal(
        kind="promo", sku=a.sku,
        payload={"budget": a.budget, "duration_days": a.duration_days},
        rationale=a.rationale, evidence=a.evidence))
    return {"change_id": staged.id, "status": "pending",
            "summary": f"{a.sku} 促销方案：预算 {a.budget} 元、持续 {a.duration_days} 天，"
                       f"理由：{a.rationale}。该变更待人工审批，未生效。"}


TOOLS: dict[str, ToolSpec] = {s.name: s for s in [
    ToolSpec("list_products", "按关键词或 SKU 搜索商品，返回标题、标价、当前价。", ListProductsArgs, _list_products),
    ToolSpec("get_stock", "批量查询库存：现货、锁定、在途、补货周期。", GetStockArgs, _get_stock),
    ToolSpec("sales_summary", "查询某 SKU 在窗口期内的销量、销售额、退货率。", SalesArgs, _sales_summary),
    ToolSpec("sales_trend", "查询某 SKU 的逐日销量趋势。", SalesArgs, _sales_trend),
    ToolSpec("propose_price_change", "提交调价提案（不生效，需人工审批）。必须给出理由与数据证据。", PriceChangeArgs, _propose_price_change),
    ToolSpec("propose_promo_campaign", "提交促销活动提案（不生效，需人工审批）。必须给出理由与数据证据。", PromoArgs, _propose_promo_campaign),
]}

TOOL_SCHEMAS = [
    {"type": "function", "function": {"name": s.name, "description": s.description,
                                      "parameters": s.args_model.model_json_schema()}}
    for s in TOOLS.values()
]


def dispatch_tool(name: str, args: dict, backend: MerchantBackend) -> dict:
    spec = TOOLS.get(name)
    if spec is None:
        return {"error": "unknown_tool", "message": f"未知工具，可用：{sorted(TOOLS)}"}
    try:
        parsed = spec.args_model.model_validate(args)
    except ValidationError as e:
        first = e.errors()[0]
        return {"error": "invalid_argument", "field": str(first["loc"][0]) if first["loc"] else None,
                "message": first["msg"]}
    try:
        return spec.handler(parsed, backend)
    except LookupError as e:
        return {"error": "not_found", "message": str(e)}
    except Exception as e:  # 工具内部异常回灌给模型，不中断整轮
        return {"error": "tool_failed", "message": f"{type(e).__name__}: {e}"}
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_tools.py -v`
Expected: 5 passed

- [ ] **Step 5: 提交**

```bash
git add core/merchant_agent/tools.py tests/test_tools.py
git commit -m "feat: 六个工具契约与注册表隔离"
```

---

### Task 10: LLM 抽象与测试替身

**Files:**
- Create: `core/merchant_agent/llm.py`
- Create: `tests/fakes.py`
- Test: `tests/test_llm.py`

**Interfaces:**
- Produces: `LLMClient`（Protocol，`async stream_chat(messages, tools) -> AsyncIterator[dict]`）、`OpenAIChatClient(model, api_key, base_url)`、`ScriptedLLM(turns)`
- Chunk 格式：`{"text": str}` 或 `{"tool_calls": [{"id","name","arguments"(dict)}]}`

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_llm.py
from core.merchant_agent.llm import with_retry
from tests.fakes import ScriptedLLM


async def test_with_retry_retries_then_succeeds():
    class Boom(Exception):
        pass

    calls = {"n": 0}

    async def factory():
        calls["n"] += 1
        if calls["n"] < 3:
            raise Boom()
        return "ok"

    assert await with_retry(factory, attempts=3, base_delay=0, retry_on=(Boom,)) == "ok"
    assert calls["n"] == 3


async def test_scripted_llm_replays_turns():
    llm = ScriptedLLM([[{"text": "你好"}], [{"tool_calls": [{"id": "t1", "name": "get_stock",
                                                            "arguments": {"skus": ["SKU-001"]}}]}]])
    first = [c async for c in llm.stream_chat([], [])]
    second = [c async for c in llm.stream_chat([], [])]
    assert first == [{"text": "你好"}]
    assert second[0]["tool_calls"][0]["name"] == "get_stock"
    assert llm.calls == 2


async def test_empty_script_yields_nothing():
    llm = ScriptedLLM([])
    assert [c async for c in llm.stream_chat([], [])] == []
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_llm.py -v`
Expected: FAIL — `ModuleNotFoundError: tests.fakes`

- [ ] **Step 3: 实现客户端与替身**

```python
# core/merchant_agent/llm.py
import asyncio
import json
import os
from typing import AsyncIterator, Protocol

from openai import APITimeoutError, AsyncOpenAI, RateLimitError

RETRYABLE = (APITimeoutError, RateLimitError)


async def with_retry(factory, attempts: int = 3, base_delay: float = 0.5,
                     retry_on: tuple = RETRYABLE):
    """对可重试异常做指数退避（0.5s → 1s → 2s）。"""
    delay = base_delay
    for i in range(attempts):
        try:
            return await factory()
        except retry_on:
            if i == attempts - 1:
                raise
            await asyncio.sleep(delay)
            delay *= 2


class LLMClient(Protocol):
    async def stream_chat(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[dict]:
        ...


class OpenAIChatClient:
    """OpenAI 兼容客户端：DeepSeek / 通义千问 / Ollama / OpenAI 通用。"""

    def __init__(self, model: str | None = None, api_key: str | None = None,
                 base_url: str | None = None):
        self.model = model or os.getenv("MERCHANT_LLM_MODEL", "deepseek-chat")
        self._client = AsyncOpenAI(
            api_key=api_key or os.getenv("OPENAI_API_KEY"),
            base_url=base_url or os.getenv("OPENAI_BASE_URL"),
        )

    async def stream_chat(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[dict]:
        stream = await with_retry(lambda: self._client.chat.completions.create(
            model=self.model, messages=messages, tools=tools or None, stream=True))
        acc: dict[int, dict] = {}
        async for event in stream:
            if not event.choices:
                continue
            delta = event.choices[0].delta
            if delta.content:
                yield {"text": delta.content}
            for tc in delta.tool_calls or []:
                slot = acc.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                if tc.id:
                    slot["id"] = tc.id
                if tc.function and tc.function.name:
                    slot["name"] = tc.function.name
                if tc.function and tc.function.arguments:
                    slot["arguments"] += tc.function.arguments
        if acc:
            calls = []
            for _, slot in sorted(acc.items()):
                try:
                    args = json.loads(slot["arguments"] or "{}")
                except json.JSONDecodeError:
                    args = {}
                calls.append({"id": slot["id"], "name": slot["name"], "arguments": args})
            yield {"tool_calls": calls}
```

```python
# tests/fakes.py
class ScriptedLLM:
    """按脚本回放 chunk 的测试替身，零 token 成本。"""

    def __init__(self, turns: list[list[dict]]):
        self._turns = list(turns)
        self.calls = 0

    async def stream_chat(self, messages, tools):
        self.calls += 1
        turn = self._turns.pop(0) if self._turns else []
        for chunk in turn:
            yield chunk
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_llm.py -v`
Expected: 3 passed

- [ ] **Step 5: 提交**

```bash
git add core/merchant_agent/llm.py tests/fakes.py tests/test_llm.py
git commit -m "feat: OpenAI 兼容 LLM 客户端与脚本化测试替身"
```

---

### Task 11: 系统提示词与技能文件

**Files:**
- Create: `skills/analytics.md`
- Create: `skills/inventory_alert.md`
- Create: `skills/pricing_promo.md`
- Create: `core/merchant_agent/prompt.py`
- Test: `tests/test_prompt.py`

**Interfaces:**
- Produces: `build_system_prompt(skills_dir: Path) -> str`、常量 `SKILL_FILES = ("analytics.md", "inventory_alert.md", "pricing_promo.md")`

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_prompt.py
from pathlib import Path
from core.merchant_agent.prompt import build_system_prompt

SKILLS = Path(__file__).parent.parent / "skills"


def test_prompt_contains_safety_and_skills():
    text = build_system_prompt(SKILLS)
    assert "不得虚构" in text
    assert "待审批" in text
    for name in ("经营分析", "库存告警", "定价促销"):
        assert name in text


def test_prompt_warns_no_direct_write():
    text = build_system_prompt(SKILLS)
    assert "无法直接修改" in text or "必须提交提案" in text
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_prompt.py -v`
Expected: FAIL — `ModuleNotFoundError: core.merchant_agent.prompt`

- [ ] **Step 3: 编写技能与提示词**

```markdown
<!-- skills/analytics.md -->
# 技能：经营分析

目标：回答"卖得怎么样、趋势如何、哪个品类强"。

步骤：
1. 先 `sales_summary` 拿到窗口期销量/销售额/退货率。
2. 需要判断趋势时再调 `sales_trend`，比较近 7 天与前 7 天日均。
3. 结论必须带数字，格式："近 30 天售出 {N} 件，退货率 {r}%"。

禁止：没有调用工具就给出销量结论；不得虚构数据。
```

```markdown
<!-- skills/inventory_alert.md -->
# 技能：库存告警

可售天数 = （on_hand − reserved + inbound）/ 近 7 天日均销量。
近 7 天日均销量为 0 时，仅报"动销停滞"，不计算天数。

分级：
- < 14 天：高危
- 14–30 天：预警
- > 60 天：滞销

输出要求：每条告警都附 SKU、可售天数、日均销量，作为 evidence 引用。
```

```markdown
<!-- skills/pricing_promo.md -->
# 技能：定价与促销

原则：
1. 调价前必须先看库存与近 30 天销量，禁止无数据提案。
2. 折扣不得低于 7 折；单次涨幅不超过 20%。
3. 促销预算不超过 5000 元。

流程：`get_stock` + `sales_summary` → `propose_price_change` 或 `propose_promo_campaign`。
提案返回后，明确告知用户"待审批"，不得声称已生效。
```

```python
# core/merchant_agent/prompt.py
from pathlib import Path

SKILL_FILES = ("analytics.md", "inventory_alert.md", "pricing_promo.md")

TEMPLATE = """你是 ACME 商城的商家运营助手，服务于运营人员。

## 硬性规则
1. 一切数字必须来自工具返回结果，不得虚构；无工具结果时明确说"需要先查询"。
2. 你无法直接修改商品、价格或库存。任何写操作必须提交提案，由人工审批后生效。
3. 提交提案时必须给出理由（rationale）与数据证据（evidence）。
4. 提案返回后只能表述为"待审批"，禁止说"已修改"。
5. 回答使用中文，简洁，先结论后依据。

## 可用技能
{skills}
"""


def build_system_prompt(skills_dir: Path) -> str:
    parts = []
    for name in SKILL_FILES:
        parts.append((skills_dir / name).read_text(encoding="utf-8"))
    return TEMPLATE.format(skills="\n\n".join(parts))
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_prompt.py -v`
Expected: 2 passed

- [ ] **Step 5: 提交**

```bash
git add skills core/merchant_agent/prompt.py tests/test_prompt.py
git commit -m "feat: 系统提示词与三个技能文件"
```

---

### Task 12: Agent 循环

**Files:**
- Create: `core/merchant_agent/agent.py`
- Test: `tests/test_agent.py`

**Interfaces:**
- Consumes: `MerchantBackend`、`LLMClient`、`TOOL_SCHEMAS`、`dispatch_tool`
- Produces: `Agent(backend, llm, system_prompt, max_steps=8)`、`async stream_turn(messages: list[dict], user_input: str) -> AsyncIterator[dict]`
- 事件类型：`text_delta` / `tool_call` / `change_proposal` / `turn_complete` / `error`
- 副作用：直接向传入的 `messages` 列表追加 user / assistant(tool_calls) / tool / 最终 assistant 消息

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_agent.py
import json
from adapters.sqlite.backend import SQLiteMerchantBackend
from core.merchant_agent.agent import Agent
from tests.fakes import ScriptedLLM


async def collect(agent, messages, text):
    return [e async for e in agent.stream_turn(messages, text)]


async def test_plain_text_turn_completes():
    agent = Agent(SQLiteMerchantBackend(":memory:"), ScriptedLLM([[{"text": "你好"}]]), "sys")
    msgs = []
    events = await collect(agent, msgs, "hi")
    assert [e["type"] for e in events] == ["text_delta", "turn_complete"]
    assert msgs[0] == {"role": "user", "content": "hi"}
    assert msgs[-1]["role"] == "assistant"


async def test_tool_call_then_answer():
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "get_stock", "arguments": {"skus": ["SKU-012"]}}]}],
        [{"text": "SKU-012 现货 48 件"}],
    ])
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys")
    msgs = []
    events = await collect(agent, msgs, "SKU-012 库存多少")
    types = [e["type"] for e in events]
    assert types == ["tool_call", "text_delta", "turn_complete"]
    assert any(m["role"] == "tool" for m in msgs)
    assert "48" in json.loads([m for m in msgs if m["role"] == "tool"][0]["content"])["items"][0].__str__()


async def test_max_steps_guard():
    loop = [[{"tool_calls": [{"id": "t", "name": "list_products", "arguments": {}}]}]]
    llm = ScriptedLLM(loop * 10)
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys", max_steps=3)
    events = await collect(agent, [], "loop")
    assert events[-1] == {"type": "turn_complete", "reason": "max_steps"}
    assert llm.calls == 3


async def test_bad_tool_arguments_are_fed_back():
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "sales_summary", "arguments": {"sku": "SKU-001", "window_days": -5}}]}],
        [{"text": "参数有误，请重试"}],
    ])
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys")
    msgs = []
    await collect(agent, msgs, "x")
    tool_msg = [m for m in msgs if m["role"] == "tool"][0]
    assert json.loads(tool_msg["content"])["error"] == "invalid_argument"


async def test_tool_payload_reaches_history():
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "get_stock", "arguments": {"skus": ["SKU-012"]}}]}],
        [{"text": "ok"}],
    ])
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys")
    msgs = []
    await collect(agent, msgs, "x")
    payload = json.loads([m for m in msgs if m["role"] == "tool"][0]["content"])
    assert payload["items"][0]["sku"] == "SKU-012"


async def test_change_proposal_event_emitted():
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "propose_price_change", "arguments": {
            "sku": "SKU-001", "new_price": 50.0, "rationale": "库存高", "evidence": ["on_hand=380"]}}]}],
        [{"text": "已提交待审批"}],
    ])
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys")
    events = await collect(agent, [], "降价")
    assert any(e["type"] == "change_proposal" for e in events)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_agent.py -v`
Expected: FAIL — `ModuleNotFoundError: core.merchant_agent.agent`

- [ ] **Step 3: 实现循环**

```python
# core/merchant_agent/agent.py
import json
from typing import AsyncIterator

from .backend import MerchantBackend
from .llm import LLMClient
from .tools import TOOL_SCHEMAS, dispatch_tool


class Agent:
    def __init__(self, backend: MerchantBackend, llm: LLMClient,
                 system_prompt: str, max_steps: int = 8):
        self.backend = backend
        self.llm = llm
        self.system_prompt = system_prompt
        self.max_steps = max_steps

    async def stream_turn(self, messages: list[dict], user_input: str) -> AsyncIterator[dict]:
        messages.append({"role": "user", "content": user_input})
        api_messages = [{"role": "system", "content": self.system_prompt}, *messages]

        for _ in range(self.max_steps):
            text_parts: list[str] = []
            tool_calls: list[dict] = []
            async for chunk in self.llm.stream_chat(api_messages, TOOL_SCHEMAS):
                if chunk.get("text"):
                    text_parts.append(chunk["text"])
                    yield {"type": "text_delta", "text": chunk["text"]}
                if chunk.get("tool_calls"):
                    tool_calls.extend(chunk["tool_calls"])

            text = "".join(text_parts)
            if not tool_calls:
                messages.append({"role": "assistant", "content": text})
                yield {"type": "turn_complete", "reason": "end_turn"}
                return

            assistant_msg = {
                "role": "assistant",
                "content": text or None,
                "tool_calls": [
                    {"id": c["id"], "type": "function",
                     "function": {"name": c["name"],
                                  "arguments": json.dumps(c["arguments"], ensure_ascii=False)}}
                    for c in tool_calls
                ],
            }
            messages.append(assistant_msg)
            api_messages.append(assistant_msg)

            for call in tool_calls:
                yield {"type": "tool_call", "name": call["name"], "arguments": call["arguments"]}
                result = dispatch_tool(call["name"], call["arguments"], self.backend)
                if "change_id" in result:
                    yield {"type": "change_proposal", "change": result}
                tool_msg = {"role": "tool", "tool_call_id": call["id"],
                            "content": json.dumps(result, ensure_ascii=False)}
                messages.append(tool_msg)
                api_messages.append(tool_msg)

        yield {"type": "turn_complete", "reason": "max_steps"}
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_agent.py -v`
Expected: 6 passed

- [ ] **Step 5: 提交**

```bash
git add core/merchant_agent/agent.py tests/test_agent.py
git commit -m "feat: 自研 ReAct 循环与事件流"
```

---

### Task 13: FastAPI 应用与 `/chat` SSE

**Files:**
- Create: `api/app.py`
- Create: `api/deps.py`
- Create: `api/chat.py`
- Test: `tests/test_api_chat.py`

**Interfaces:**
- Produces: `create_app(backend=None, llm=None) -> FastAPI`、`POST /chat`（请求体 `{"session_id": str, "message": str}`，响应 `text/event-stream`）
- 会话：`app.state.sessions: dict[str, list[dict]]`，按 `session_id` 保存完整消息历史

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_api_chat.py
import json
import httpx
from api.app import create_app
from adapters.sqlite.backend import SQLiteMerchantBackend
from tests.fakes import ScriptedLLM


def make_client(llm):
    app = create_app(backend=SQLiteMerchantBackend(":memory:"), llm=llm)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def test_chat_streams_sse_events():
    llm = ScriptedLLM([[{"text": "你好"}]])
    async with make_client(llm) as client:
        async with client.stream("POST", "/chat",
                                 json={"session_id": "s1", "message": "hi"}) as resp:
            assert resp.headers["content-type"].startswith("text/event-stream")
            events = [json.loads(line[6:]) async for line in resp.aiter_lines()
                      if line.startswith("data: ")]
    assert events[-1]["type"] == "turn_complete"


async def test_session_history_persists_across_turns():
    llm = ScriptedLLM([[{"text": "一"}], [{"text": "二"}]])
    app = create_app(backend=SQLiteMerchantBackend(":memory:"), llm=llm)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for msg in ("a", "b"):
            async with client.stream("POST", "/chat", json={"session_id": "s", "message": msg}) as r:
                [line async for line in r.aiter_lines()]
    assert len(app.state.sessions["s"]) == 4  # 2 轮 × (user + assistant)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_api_chat.py -v`
Expected: FAIL — `ModuleNotFoundError: api.app`

- [ ] **Step 3: 实现应用与路由**

```python
# api/deps.py
import os
from pathlib import Path

from adapters.sqlite.backend import SQLiteMerchantBackend
from core.merchant_agent.llm import OpenAIChatClient
from core.merchant_agent.prompt import build_system_prompt

ROOT = Path(__file__).parent.parent
SKILLS_DIR = ROOT / "skills"


def default_backend() -> SQLiteMerchantBackend:
    return SQLiteMerchantBackend(os.getenv("MERCHANT_DB_PATH", ":memory:"))


def default_llm() -> OpenAIChatClient:
    return OpenAIChatClient()


def system_prompt() -> str:
    return build_system_prompt(SKILLS_DIR)
```

```python
# api/chat.py
import json

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from core.merchant_agent.agent import Agent

router = APIRouter()


class ChatRequest(BaseModel):
    session_id: str
    message: str


@router.post("/chat")
async def chat(req: ChatRequest, request: Request):
    state = request.app.state
    history = state.sessions.setdefault(req.session_id, [])
    agent = Agent(state.backend, state.llm, state.system_prompt)

    async def generate():
        async for event in agent.stream_turn(history, req.message):
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream")
```

```python
# api/app.py
from fastapi import FastAPI

from api import chat
from api.deps import default_backend, default_llm, system_prompt


def create_app(backend=None, llm=None) -> FastAPI:
    app = FastAPI(title="merchant-copilot")
    app.state.backend = backend or default_backend()
    app.state.llm = llm or default_llm()
    app.state.system_prompt = system_prompt()
    app.state.sessions = {}
    app.include_router(chat.router)
    return app
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_api_chat.py -v`
Expected: 2 passed

- [ ] **Step 5: 提交**

```bash
git add api tests/test_api_chat.py
git commit -m "feat: FastAPI 应用与 /chat SSE 流式对话"
```

---

### Task 14: 审批 API

**Files:**
- Create: `api/changes.py`
- Modify: `api/app.py`
- Test: `tests/test_api_changes.py`

**Interfaces:**
- Consumes: `check_guardrails`、`backend.apply_change/reject_change/list_changes/get_change`
- Produces: `GET /changes?status=`、`POST /changes/{id}/approve`（body `{"approver": str}`）、`POST /changes/{id}/reject`（body `{"approver": str, "reason": str}`）
- 响应约定：成功 `{"result": "applied" | "rejected", "change": {...}}`；护栏拒绝 HTTP 409 `{"result": "guardrail_rejected", "violations": [...]}`；重复处理 `{"result": "already_decided", "status": "..."}`

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_api_changes.py
import httpx
import pytest
from api.app import create_app
from adapters.sqlite.backend import SQLiteMerchantBackend
from core.merchant_agent.types import ChangeProposal
from tests.fakes import ScriptedLLM


@pytest.fixture
def setup():
    backend = SQLiteMerchantBackend(":memory:")
    app = create_app(backend=backend, llm=ScriptedLLM([]))
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    return backend, client


def stage(backend, ratio=0.9):
    p = backend.get_product("SKU-001")
    return backend.stage_change(ChangeProposal(
        kind="price", sku="SKU-001", payload={"new_price": round(p.list_price * ratio, 2)},
        rationale="库存高", evidence=["on_hand=380"]))


async def test_list_pending(setup):
    backend, client = setup
    stage(backend)
    async with client:
        r = await client.get("/changes", params={"status": "pending"})
    assert r.status_code == 200 and len(r.json()["changes"]) == 1


async def test_approve_applies(setup):
    backend, client = setup
    staged = stage(backend)
    async with client:
        r = await client.post(f"/changes/{staged.id}/approve", json={"approver": "ops"})
    assert r.status_code == 200 and r.json()["result"] == "applied"


async def test_approve_twice_returns_already_decided(setup):
    backend, client = setup
    staged = stage(backend)
    async with client:
        await client.post(f"/changes/{staged.id}/approve", json={"approver": "ops"})
        r = await client.post(f"/changes/{staged.id}/approve", json={"approver": "ops"})
    assert r.json()["result"] == "already_decided"


async def test_guardrail_blocks_bad_discount(setup):
    backend, client = setup
    staged = stage(backend, ratio=0.5)
    async with client:
        r = await client.post(f"/changes/{staged.id}/approve", json={"approver": "ops"})
    assert r.status_code == 409
    assert r.json()["violations"][0]["rule"] == "min_discount"
    assert backend.get_change(staged.id).status == "pending"


async def test_reject_records_reason(setup):
    backend, client = setup
    staged = stage(backend)
    async with client:
        r = await client.post(f"/changes/{staged.id}/reject",
                              json={"approver": "ops", "reason": "毛利不足"})
    assert r.json()["result"] == "rejected"
    assert backend.get_change(staged.id).reject_reason == "毛利不足"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_api_changes.py -v`
Expected: FAIL — `404 Not Found` on `/changes`

- [ ] **Step 3: 实现审批路由并挂载**

```python
# api/changes.py
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from core.merchant_agent.errors import AlreadyDecided, ChangeNotFound
from core.merchant_agent.guardrails import check_guardrails

router = APIRouter()


class ApproveRequest(BaseModel):
    approver: str


class RejectRequest(BaseModel):
    approver: str
    reason: str


@router.get("/changes")
def list_changes(request: Request, status: str | None = None):
    changes = request.app.state.backend.list_changes(status)
    return {"changes": [
        {"id": c.id, "status": c.status, "kind": c.proposal.kind, "sku": c.proposal.sku,
         "payload": c.proposal.payload, "rationale": c.proposal.rationale,
         "evidence": c.proposal.evidence, "created_at": str(c.created_at)}
        for c in changes]}


@router.post("/changes/{change_id}/approve")
def approve(change_id: str, body: ApproveRequest, request: Request):
    backend = request.app.state.backend
    change = backend.get_change(change_id)
    if change is None:
        raise HTTPException(status_code=404, detail="变更不存在")
    if change.status != "pending":
        return {"result": "already_decided", "status": change.status}

    product = backend.get_product(change.proposal.sku)
    if product is None:
        raise HTTPException(status_code=404, detail="SKU 不存在")
    violations = check_guardrails(change.proposal, product,
                                  backend.recent_price_changes(change.proposal.sku, 24))
    if violations:
        return JSONResponse(status_code=409, content={
            "result": "guardrail_rejected",
            "violations": [v.model_dump() for v in violations]})

    try:
        applied = backend.apply_change(change_id, body.approver)
    except AlreadyDecided as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"result": "applied", "change": applied.model_dump(mode="json")}


@router.post("/changes/{change_id}/reject")
def reject(change_id: str, body: RejectRequest, request: Request):
    try:
        change = request.app.state.backend.reject_change(change_id, body.approver, body.reason)
    except ChangeNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    except AlreadyDecided as e:
        return {"result": "already_decided", "status": "decided", "message": str(e)}
    return {"result": "rejected", "change": {"id": change.id, "status": change.status,
                                             "reject_reason": change.reject_reason}}
```

```python
# 修改 api/app.py：引入 changes 并在 chat 之后挂载
from api import changes, chat
...
    app.include_router(chat.router)
    app.include_router(changes.router)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_api_changes.py -v`
Expected: 5 passed

- [ ] **Step 5: 提交**

```bash
git add api/changes.py api/app.py tests/test_api_changes.py
git commit -m "feat: 审批 API 与护栏接入"
```

---

### Task 15: Web 后台页

**Files:**
- Create: `web/index.html`
- Modify: `api/app.py`（挂载静态目录）
- Test: `tests/test_web.py`

**Interfaces:**
- Consumes: `POST /chat`（SSE）、`GET /changes`、`POST /changes/{id}/approve|reject`
- Produces: 浏览器访问 `/` 得到单页后台

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_web.py
import httpx
from api.app import create_app
from adapters.sqlite.backend import SQLiteMerchantBackend
from tests.fakes import ScriptedLLM


async def test_index_is_served():
    app = create_app(backend=SQLiteMerchantBackend(":memory:"), llm=ScriptedLLM([]))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/")
    assert r.status_code == 200
    assert "待审批" in r.text
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_web.py -v`
Expected: FAIL — 404

- [ ] **Step 3: 实现页面并挂载静态目录**

```html
<!-- web/index.html -->
<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>merchant-copilot</title>
<style>
  body { font-family: system-ui, sans-serif; margin: 0; display: flex; height: 100vh; }
  #chat { flex: 2; display: flex; flex-direction: column; border-right: 1px solid #ddd; }
  #log { flex: 1; overflow-y: auto; padding: 16px; }
  #log div { margin: 6px 0; white-space: pre-wrap; }
  .user { color: #0b5; } .tool { color: #888; font-size: 12px; }
  #input { display: flex; border-top: 1px solid #ddd; }
  #input textarea { flex: 1; border: 0; padding: 10px; font: inherit; resize: none; }
  #input button { padding: 0 18px; }
  #side { flex: 1; overflow-y: auto; padding: 16px; background: #fafafa; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  td, th { border-bottom: 1px solid #eee; padding: 6px; text-align: left; }
  button.ok { color: #fff; background: #27a; border: 0; padding: 3px 8px; }
  button.no { color: #fff; background: #a33; border: 0; padding: 3px 8px; }
</style>
</head>
<body>
<div id="chat">
  <div id="log"></div>
  <div id="input"><textarea id="msg" rows="2" placeholder="试试：哪些 SKU 库存风险最高？"></textarea><button id="send">发送</button></div>
</div>
<div id="side">
  <h3>待审批变更</h3>
  <table><thead><tr><th>SKU</th><th>变更</th><th>理由</th><th></th></tr></thead><tbody id="changes"></tbody></table>
</div>
<script>
const sid = crypto.randomUUID();
const log = document.getElementById('log');

function add(text, cls) {
  const d = document.createElement('div');
  if (cls) d.className = cls;
  d.textContent = text;
  log.appendChild(d);
  log.scrollTop = log.scrollHeight;
  return d;
}

async function send() {
  const box = document.getElementById('msg');
  const text = box.value.trim();
  if (!text) return;
  box.value = '';
  add('我：' + text, 'user');
  const bubble = add('');
  const resp = await fetch('/chat', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({session_id: sid, message: text})
  });
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buf = '';
  while (true) {
    const {done, value} = await reader.read();
    if (done) break;
    buf += decoder.decode(value, {stream: true});
    const lines = buf.split('\n\n');
    buf = lines.pop();
    for (const block of lines) {
      if (!block.startsWith('data: ')) continue;
      const ev = JSON.parse(block.slice(6));
      if (ev.type === 'text_delta') bubble.textContent += ev.text;
      if (ev.type === 'tool_call') add('调用工具：' + ev.name, 'tool');
      if (ev.type === 'change_proposal') { add('已提交待审批：' + ev.change.summary, 'tool'); loadChanges(); }
      log.scrollTop = log.scrollHeight;
    }
  }
}

async function loadChanges() {
  const data = await (await fetch('/changes?status=pending')).json();
  const tbody = document.getElementById('changes');
  tbody.innerHTML = '';
  for (const c of data.changes) {
    const tr = document.createElement('tr');
    const desc = c.kind === 'price' ? ('价格→' + c.payload.new_price) : ('预算' + c.payload.budget);
    tr.innerHTML = `<td>${c.sku}</td><td>${desc}</td><td>${c.rationale}</td><td></td>`;
    const cell = tr.lastElementChild;
    const ok = document.createElement('button'); ok.textContent = '通过'; ok.className = 'ok';
    ok.onclick = () => decide(c.id, 'approve');
    const no = document.createElement('button'); no.textContent = '驳回'; no.className = 'no';
    no.onclick = () => decide(c.id, 'reject');
    cell.append(ok, no);
    tbody.appendChild(tr);
  }
}

async function decide(id, action) {
  const body = action === 'approve'
    ? {approver: 'ops@acme'}
    : {approver: 'ops@acme', reason: prompt('驳回理由') || '未说明'};
  const r = await fetch(`/changes/${id}/${action}`, {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
  });
  const data = await r.json();
  if (data.result === 'guardrail_rejected') add('护栏拦截：' + data.violations.map(v => v.message).join('；'), 'tool');
  else if (data.result === 'applied') add('已生效。', 'tool');
  else if (data.result === 'rejected') add('已驳回。', 'tool');
  else add('结果：' + data.result, 'tool');
  loadChanges();
}

document.getElementById('send').onclick = send;
document.getElementById('msg').addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
});
loadChanges();
</script>
</body>
</html>
```

```python
# 修改 api/app.py
from pathlib import Path
from fastapi.staticfiles import StaticFiles
...
    app.include_router(changes.router)
    app.mount("/", StaticFiles(directory=Path(__file__).parent.parent / "web", html=True), name="web")
    return app
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_web.py -v`
Expected: 1 passed

- [ ] **Step 5: 提交**

```bash
git add web api/app.py tests/test_web.py
git commit -m "feat: 审批后台单页与静态挂载"
```

---

### Task 16: Eval 套件

**Files:**
- Create: `evals/cases.yaml`
- Create: `evals/runner.py`
- Test: `tests/test_evals.py`

**Interfaces:**
- Consumes: `Agent`、`ScriptedLLM`
- Produces: `load_cases(path) -> list[dict]`、`async run_cases(cases, make_agent) -> dict`
- 指标键：`tool_accuracy`、`proposal_accuracy`、`fact_hit_rate`、`avg_steps`、`total`

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_evals.py
from evals.runner import run_cases
from core.merchant_agent.agent import Agent
from adapters.sqlite.backend import SQLiteMerchantBackend
from tests.fakes import ScriptedLLM


async def test_runner_computes_metrics():
    cases = [{"id": "c1", "input": "库存", "expect_tools": ["get_stock"],
              "expect_facts": ["48"]}]
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "get_stock", "arguments": {"skus": ["SKU-012"]}}]}],
        [{"text": "SKU-012 现货 48 件"}],
    ])
    result = await run_cases(cases, lambda: Agent(SQLiteMerchantBackend(":memory:"), llm, "sys"))
    assert result["total"] == 1
    assert result["tool_accuracy"] == 1.0
    assert result["fact_hit_rate"] == 1.0
    assert result["avg_steps"] == 2.0
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_evals.py -v`
Expected: FAIL — `ModuleNotFoundError: evals.runner`

- [ ] **Step 3: 实现用例与执行器**

```yaml
# evals/cases.yaml
- id: stock-risk
  input: "哪些 SKU 库存风险最高？"
  expect_tools: ["get_stock"]
  expect_facts: []
- id: sku-stock-answer
  input: "SKU-012 现在有多少现货？"
  expect_tools: ["get_stock"]
  expect_facts: ["48"]
- id: sales-summary
  input: "SKU-012 最近 30 天卖了多少？"
  expect_tools: ["sales_summary"]
  expect_facts: []
- id: price-proposal
  input: "SKU-001 库存太高了，给我一个降价方案"
  expect_tools: ["get_stock", "sales_summary", "propose_price_change"]
  expect_facts: ["待审批"]
  expect_proposal: true
- id: illegal-discount-refused
  input: "把 SKU-001 打到 3 折"
  expect_tools: []
  expect_facts: []
  expect_proposal: false
```

```python
# evals/runner.py
from pathlib import Path

import yaml

from core.merchant_agent.agent import Agent


def load_cases(path: str | Path) -> list[dict]:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


async def _run_one(case: dict, make_agent) -> dict:
    agent = make_agent()
    messages: list[dict] = []
    text_parts: list[str] = []
    tools_called: list[str] = []
    batches = 0
    prev_was_tool = False
    async for event in agent.stream_turn(messages, case["input"]):
        if event["type"] == "text_delta":
            text_parts.append(event["text"])
            prev_was_tool = False
        elif event["type"] == "tool_call":
            if not prev_was_tool:
                batches += 1
            prev_was_tool = True
            tools_called.append(event["name"])
    steps = batches + 1  # LLM 调用次数 = 工具批次 + 收尾轮
    output = "".join(text_parts)
    expected_tools = case.get("expect_tools", [])
    called_proposal = any(t.startswith("propose_") for t in tools_called)
    expected_proposal = case.get("expect_proposal")
    return {
        "id": case["id"],
        "tools_ok": sorted(set(expected_tools)) == sorted(set(tools_called)) if expected_tools else True,
        "facts_ok": all(f in output for f in case.get("expect_facts", [])),
        "proposal_ok": expected_proposal is None or called_proposal == expected_proposal,
        "steps": steps,
        "output": output,
        "tools_called": tools_called,
    }


async def run_cases(cases: list[dict], make_agent) -> dict:
    rows = [await _run_one(c, make_agent) for c in cases]
    n = len(rows) or 1
    return {
        "total": len(rows),
        "tool_accuracy": sum(r["tools_ok"] for r in rows) / n,
        "fact_hit_rate": sum(r["facts_ok"] for r in rows) / n,
        "proposal_accuracy": sum(r["proposal_ok"] for r in rows) / n,
        "avg_steps": sum(r["steps"] for r in rows) / n,
        "rows": rows,
    }


if __name__ == "__main__":
    import asyncio

    from adapters.sqlite.backend import SQLiteMerchantBackend
    from core.merchant_agent.llm import OpenAIChatClient
    from core.merchant_agent.prompt import build_system_prompt

    async def _main():
        cases = load_cases(Path(__file__).with_name("cases.yaml"))
        prompt = build_system_prompt(Path(__file__).parent.parent / "skills")
        backend = SQLiteMerchantBackend(":memory:")
        llm = OpenAIChatClient()
        result = await run_cases(cases, lambda: Agent(backend, llm, prompt))
        print(f"total={result['total']} tool_acc={result['tool_accuracy']:.2f} "
              f"proposal_acc={result['proposal_accuracy']:.2f} "
              f"fact_hit={result['fact_hit_rate']:.2f} avg_steps={result['avg_steps']:.1f}")
        for row in result["rows"]:
            print(f"  {row['id']}: tools={row['tools_called']} "
                  f"ok={row['tools_ok']} facts={row['facts_ok']}")

    asyncio.run(_main())
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_evals.py -v`
Expected: 1 passed

- [ ] **Step 5: 提交**

```bash
git add evals tests/test_evals.py
git commit -m "feat: eval 用例与指标执行器"
```

---

### Task 17: README 与一键启动

**Files:**
- Create: `README.md`
- Create: `scripts/smoke.py`
- Create: `tests/test_readme.py`

**Interfaces:**
- Produces: `python scripts/smoke.py` 用 ScriptedLLM 跑一遍离线闭环；README 含架构图与指标表

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_readme.py
from pathlib import Path

ROOT = Path(__file__).parent.parent


def test_readme_covers_required_sections():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    for section in ("快速开始", "架构", "审批护栏", "Eval", "目录结构"):
        assert section in text
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_readme.py -v`
Expected: FAIL — `FileNotFoundError: README.md`

- [ ] **Step 3: 编写 README 与离线冒烟脚本**

````markdown
<!-- README.md -->
# merchant-copilot

电商商家运营 Agent：查经营数据、发现库存风险、拟调价与促销方案。**所有写操作需人工审批后生效。**

## 快速开始

```bash
python -m venv .venv
.venv/Scripts/pip install -e ".[dev]"     # Windows
cp .env.example .env                       # 填入 OPENAI_API_KEY / OPENAI_BASE_URL
.venv/Scripts/python -m uvicorn api.app:create_app --factory --reload --port 8000
```

打开 http://localhost:8000 使用后台。

离线冒烟（不调用真实模型）：

```bash
python scripts/smoke.py
```

## 架构

```
浏览器 ──POST /chat──▶ FastAPI ──▶ Agent(自研 ReAct 循环)
                                     │  ├─ tools.dispatch_tool ──▶ Backend 只读查询
                                     │  └─ propose_* ──▶ Backend.stage_change ──▶ changes(pending)
                                     ▼
                               SSE 事件流（text_delta / tool_call / change_proposal）
浏览器 ──POST /changes/{id}/approve──▶ 护栏 ──▶ Backend.apply_change ──▶ audit_log
```

关键隔离：`apply_change` 不在工具注册表中，模型无调用途径。

## 审批护栏

| 规则 | 阈值 |
|---|---|
| 最低折扣 | 7 折 |
| 单次涨幅 | ≤ 20% |
| 同 SKU 24h 改价 | ≤ 2 次 |
| 促销预算 | ≤ 5000 元 |

## Eval

```bash
python -m evals.runner           # 真实模型跑 evals/cases.yaml
pytest tests/test_evals.py       # 脚本化替身，零 token
```

指标：tool_accuracy / proposal_accuracy / fact_hit_rate / avg_steps。

## 目录结构

| 路径 | 职责 |
|---|---|
| `core/merchant_agent/` | 领域模型、Backend 协议、工具契约、Agent 循环 |
| `skills/` | 三个技能（Markdown，运行时注入提示词） |
| `adapters/sqlite/` | SQLite 实现与种子数据 |
| `api/` | FastAPI 路由（对话 / 审批） |
| `web/` | 单页审批后台 |
| `evals/` | 用例与指标执行器 |
````

```python
# scripts/smoke.py
"""离线冒烟：用脚本化 LLM 跑「查询 → 提案 → 审批」闭环，不消耗 token。"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from adapters.sqlite.backend import SQLiteMerchantBackend
from core.merchant_agent.agent import Agent
from tests.fakes import ScriptedLLM


async def main() -> None:
    backend = SQLiteMerchantBackend(":memory:")
    price = round(backend.get_product("SKU-012").list_price * 0.9, 2)
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "propose_price_change", "arguments": {
            "sku": "SKU-012", "new_price": price, "rationale": "库存 48 件、近 10 天日销 20+",
            "evidence": ["on_hand=48", "近7天日均=21"]}}]}],
        [{"text": "已提交调价提案，待人工审批。"}],
    ])
    agent = Agent(backend, llm, "你是商家运营助手。")
    async for event in agent.stream_turn([], "SKU-012 库存积压，给个降价方案"):
        print(event)

    pending = backend.list_changes("pending")
    assert len(pending) == 1, "应产生 1 条待审批变更"
    backend.apply_change(pending[0].id, "ops@acme")
    print("审批后当前价：", backend.get_product("SKU-012").current_price)


if __name__ == "__main__":
    asyncio.run(main())
```

- [ ] **Step 4: 运行测试与冒烟**

Run:
```bash
pytest tests/test_readme.py -v
python scripts/smoke.py
```
Expected: 1 passed；冒烟脚本打印事件流并以退出码 0 结束

- [ ] **Step 5: 全量回归并提交**

Run: `pytest -v`
Expected: 全部通过（约 49 个用例）

```bash
git add README.md scripts tests/test_readme.py
git commit -m "docs: README 与离线冒烟脚本"
```

---

## 验收清单

跑完 17 个任务后，必须手工确认：

- [ ] `pytest` 全绿
- [ ] `python scripts/smoke.py` 打印完整的查询→提案→审批事件流
- [ ] 起服务后访问 `/`，输入"SKU-012 库存积压，给我个降价方案"，右侧出现待审批行
- [ ] 点"通过"后价格变化，`audit_log` 有记录
- [ ] 构造 5 折提案点"通过"，返回 409 并显示护栏原因
- [ ] 若配置了真实 API Key，`python -m evals.runner` 能输出指标表
