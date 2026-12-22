from abc import ABC, abstractmethod


class RefundLedger(ABC):
    """Where refunds are recorded until the gateway confirms them."""

    @abstractmethod
    def unsettled(self) -> list[str]: ...

    @abstractmethod
    def settle(self, refund_id: str) -> None: ...
