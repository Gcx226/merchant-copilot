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
