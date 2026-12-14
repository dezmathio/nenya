"""Shopping cart totals.

README documents prices in dollars; tests expect checkout_total in cents.
"""


from decimal import Decimal

def line_total_cents(price_cents: int, qty: int) -> int:
    return int(Decimal(price_cents) * qty)


def checkout_total(items: list[tuple[int, int]]) -> int:
    """Sum line totals. Each item is (price_in_dollars_as_int, quantity)."""
    total = 0
    for price_dollars, qty in items:
        total += line_total_cents(price_dollars, qty)
    return total
