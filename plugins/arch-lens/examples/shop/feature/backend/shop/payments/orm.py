from sqlalchemy import ForeignKey, Index, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class PaymentRow(Base):
    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    gateway_ref: Mapped[str] = mapped_column(String(64))
    refunded_cents: Mapped[int] = mapped_column(default=0)


class RefundEntryRow(Base):
    __tablename__ = "refund_entries"
    __table_args__ = (Index("ix_refund_entries_open", "gateway_ref", postgresql_where="NOT settled"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("payments.id", ondelete="CASCADE"))
    gateway_ref: Mapped[str] = mapped_column(String(64), unique=True)
    reason: Mapped[str | None] = mapped_column(String(200))
    settled: Mapped[bool] = mapped_column(default=False)
