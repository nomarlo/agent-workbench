from sqlalchemy import select, update
from sqlalchemy.orm import Session

from shop.payments.ledger import RefundLedger
from shop.payments.orm import RefundEntryRow


class SqlRefundLedger(RefundLedger):
    def __init__(self, session: Session):
        self._session = session

    def unsettled(self) -> list[str]:
        return list(self._session.scalars(select(RefundEntryRow.gateway_ref).where(RefundEntryRow.settled.is_(False))))

    def settle(self, refund_id: str) -> None:
        self._session.execute(
            update(RefundEntryRow).where(RefundEntryRow.gateway_ref == refund_id).values(settled=True)
        )
        self._session.commit()
