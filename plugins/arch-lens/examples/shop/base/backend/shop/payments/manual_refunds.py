"""Refunds before the refund button: support exports this list and works through it by hand."""


def pending_manual_refunds(orders: list) -> list:
    return [order for order in orders if order.status == "refund-requested"]
