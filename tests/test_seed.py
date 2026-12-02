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


def test_product_titles_start_with_own_category():
    conn = init_db(":memory:")
    ensure_seeded(conn)
    rows = conn.execute("SELECT title, category FROM products").fetchall()
    assert len(rows) == 30
    for title, category in rows:
        assert title.startswith(category + "·")
