def test_package_importable():
    import core.merchant_agent  # noqa: F401
    import adapters.sqlite  # noqa: F401
    import api  # noqa: F401
