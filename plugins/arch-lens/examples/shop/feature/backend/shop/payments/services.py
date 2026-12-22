from shop.payments import RefundLedger, gateway


class ReconcileRefunds:
    """Settles every refund the gateway has paid out."""

    def __init__(self, ledger: RefundLedger):
        self._ledger = ledger

    def run(self) -> int:
        settled = 0
        for refund_id in self._ledger.unsettled():
            if self._is_paid_out(refund_id):
                self._ledger.settle(refund_id)
                settled += 1
        return settled

    def _is_paid_out(self, refund_id: str) -> bool:
        return gateway.refund_status(refund_id) == "paid_out"
