"""只读经营接口：概览 KPI、商品明细、全店销量趋势。

数据锚点来自确定性种子（random.Random(42)，截至 2026-12-01 的 30 天）：
- 全店 30 天 5658 件、营收 3,043,211.46、退货率 238/5658≈4.2%
- SKU-012 可售 (48-8+2)/22.57≈1.9 天（断货风险）
- SKU-006 可售 (263+25)/3.57≈80.6 天（滞销）
- 退货率 >10% 的只有 SKU-014(23.6%) 与 SKU-028(14.7%)
"""

import httpx

from adapters.sqlite.backend import SQLiteMerchantBackend
from api.app import create_app
from tests.fakes import ScriptedLLM


def make_client():
    app = create_app(backend=SQLiteMerchantBackend(":memory:"), llm=ScriptedLLM([]))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def test_overview_kpis():
    async with make_client() as c:
        r = await c.get("/api/overview")
    assert r.status_code == 200
    k = r.json()["kpis"]
    assert k["sku_count"] == 30
    assert k["units_30d"] == 5658
    assert abs(k["revenue_30d"] - 3043211.46) < 0.01
    assert k["return_rate_30d"] == 0.042
    assert k["latest_date"] == "2026-12-01"


async def test_overview_risk_list_covers_overstock_and_stockout():
    async with make_client() as c:
        r = await c.get("/api/overview")
    risk = {x["sku"]: x for x in r.json()["risk_skus"]}
    assert risk["SKU-012"]["risk_type"] == "stockout"
    assert risk["SKU-012"]["days_of_supply"] == 1.9
    assert risk["SKU-006"]["risk_type"] == "overstock"
    assert risk["SKU-006"]["days_of_supply"] == 80.6
    # 只收异常项，且断货排在滞销之前（先止损再清库存）
    assert all(x["risk_type"] in ("stockout", "overstock") for x in r.json()["risk_skus"])
    types = [x["risk_type"] for x in r.json()["risk_skus"]]
    assert types == sorted(types, key=lambda t: t != "stockout")


async def test_overview_high_return_skus():
    async with make_client() as c:
        r = await c.get("/api/overview")
    hr = {x["sku"]: x for x in r.json()["high_return"]}
    assert set(hr) == {"SKU-014", "SKU-028"}
    assert hr["SKU-014"]["return_rate"] == 0.236
    assert hr["SKU-014"]["title"]


async def test_products_table_paging_and_search():
    async with make_client() as c:
        page = await c.get("/api/products", params={"limit": 5})
        one = await c.get("/api/products", params={"q": "SKU-012"})
    d = page.json()
    assert d["total"] == 30
    assert len(d["items"]) == 5
    assert d["items"][0]["sku"] == "SKU-001"
    item = one.json()["items"][0]
    assert item["sku"] == "SKU-012"
    assert item["on_hand"] == 48
    assert item["days_of_supply"] == 1.9
    assert item["units_30d"] > 0
    assert item["return_rate"] == round(item["return_rate"], 3)


async def test_sales_trend_aggregates_store():
    async with make_client() as c:
        r = await c.get("/api/sales/trend", params={"days": 30})
    body = r.json()
    pts = body["points"]
    assert body["window_days"] == 30
    assert len(pts) == 30
    assert pts[-1]["date"] == "2026-12-01"
    assert sum(p["units"] for p in pts) == 5658


async def test_sales_trend_days_clamped():
    async with make_client() as c:
        big = await c.get("/api/sales/trend", params={"days": 999})
        small = await c.get("/api/sales/trend", params={"days": 1})
    # 上限 90（数据只有 30 天），下限 7
    assert len(big.json()["points"]) == 30
    assert small.json()["window_days"] == 7
    assert len(small.json()["points"]) == 7
