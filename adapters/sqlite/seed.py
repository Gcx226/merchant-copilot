"""确定性种子数据：30 个 SKU、库存与近 30 天销量。"""

import random
import sqlite3
from datetime import date, timedelta

CATEGORIES = ["户外装备", "厨房家电", "个护美妆"]
NOUNS = ["帐篷", "睡袋", "炉具", "水壶", "头灯", "登山杖", "防潮垫", "保温杯",
         "电煮锅", "空气炸锅", "破壁机", "电水壶", "咖啡机", "养生壶", "打蛋器",
         "精华液", "面霜", "洁面乳", "防晒霜", "面膜", "唇膏", "眼霜", "爽肤水",
         "洗发水", "护发素", "沐浴露", "身体乳", "牙膏", "剃须刀", "梳子"]


def ensure_seeded(conn: sqlite3.Connection) -> None:
    """若库中已有商品则直接返回，保持可重复调用。"""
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
