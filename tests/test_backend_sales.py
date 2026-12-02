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
