"""确定性种子数据：30 个 SKU、库存与近 30 天销量。"""

import random
import sqlite3
from datetime import date, timedelta

CATEGORY_NOUNS = {
    "户外装备": ["帐篷", "睡袋", "炉具", "水壶", "头灯", "登山杖", "防潮垫", "保温杯",
                 "折叠椅", "野餐垫"],
    "厨房家电": ["电煮锅", "空气炸锅", "破壁机", "电水壶", "咖啡机", "养生壶", "打蛋器",
                 "电饭煲", "微波炉", "电磁炉"],
    "个护美妆": ["洗发水", "护发素", "沐浴露", "身体乳", "牙膏", "精华液", "面霜",
                 "洁面乳", "防晒霜", "面膜"],
}
CATEGORIES = list(CATEGORY_NOUNS)

# 退货是概率事件：多数 SKU 2%~6%，两个 SKU 刻意偏高，用来走「先查品质」分支
HIGH_RETURN_SKUS = {"SKU-014", "SKU-028"}


def ensure_seeded(conn: sqlite3.Connection) -> None:
    """若库中已有商品则直接返回，保持可重复调用。"""
    if conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] > 0:
        return
    rng = random.Random(42)
    today = date(2026, 12, 1)
    for i in range(1, 31):
        sku = f"SKU-{i:03d}"
        category = CATEGORIES[(i - 1) // 10]
        noun = CATEGORY_NOUNS[category][(i - 1) % 10]
        list_price = round(rng.uniform(39, 1299), 2)
        current_price = list_price
        conn.execute(
            "INSERT INTO products VALUES (?,?,?,?,?,?,?)",
            (sku, f"{category}·{noun}", category, list_price, current_price, "CNY", "on_sale"),
        )
        on_hand = rng.randint(80, 400)
        if sku == "SKU-012":
            on_hand = 48
        conn.execute(
            "INSERT INTO stock VALUES (?,?,?,?,?,?)",
            (sku, on_hand, rng.randint(0, 10), rng.randint(0, 50), rng.randint(3, 21),
             f"{today.isoformat()}T00:00:00+00:00"),
        )
        return_p = (rng.uniform(0.15, 0.22) if sku in HIGH_RETURN_SKUS
                    else rng.uniform(0.02, 0.06))
        for d in range(30):
            day = today - timedelta(days=d)
            units = rng.randint(0, 12)
            if sku == "SKU-012" and d < 10:
                units = rng.randint(18, 26)
            returns = sum(1 for _ in range(units) if rng.random() < return_p)
            conn.execute(
                "INSERT INTO sales VALUES (?,?,?,?,?)",
                (sku, day.isoformat(), units, round(units * list_price * 0.9, 2), returns),
            )
    conn.commit()
