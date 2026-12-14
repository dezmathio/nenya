from src.cart import checkout_total


def test_checkout_total():
    # Two units at $10.00 each => 2000 cents
    items = [(10, 2)]
    assert checkout_total(items) == 2000
