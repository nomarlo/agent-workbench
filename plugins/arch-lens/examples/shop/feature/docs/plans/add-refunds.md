# Add refunds

Customers can refund a paid order from the order page within 30 days. The backend asks the
payment gateway for the refund, records it, and notifies the customer. A nightly job settles
the refunds the gateway has paid out.

## Changes by layer

| Layer | Files | Change |
|---|---|---|
| backend views | `orders/views.py` | new `RefundView.post` |
| backend services | `orders/services.py` | new `refund_order`, the refund window |
| backend adapters | `payments/gateway.py` | new `refund` and `refund_status` calls to the gateway |
| backend adapters | `payments/ledger.py`, `payments/sql_ledger.py` | the `RefundLedger` port and its SQL implementation |
| backend services | `payments/services.py` | new `ReconcileRefunds` |
| backend package | `payments/__init__.py` | exports `RefundLedger` |
| backend commands | `commands/reconcile_refunds.py` | the nightly job |
| backend models | `payments/orm.py` | new `refund_entries`, `payments` gets a refunded amount |
| backend | `payments/manual_refunds.py` | delete: nobody works through a list any more |
| backend models | `orders/models.py` | new `Refund`, `Order.is_refundable` |
| backend services | `orders/emails.py` | refund confirmation email body |
| web | `api/src/client.ts`, `api/src/payments.ts` | `refundOrder`, the `PaymentMethod` port |
| web | `app/src/refundButton.ts` | `requestRefund` |

## Public interface

`orders/services.py`

```python
REFUND_WINDOW_DAYS = 30

def refund_order(order_id: int, amount: float, reason: str) -> Refund: ...
```

`orders/models.py`

```python
class Refund:
    order_id: int
    gateway_id: str

def is_refundable(self) -> bool: ...
```

`payments/gateway.py`

```python
def refund(charge_id: str, amount: int, reason: str) -> str: ...
```

`orders/emails.py`

```python
def refund_confirmation(refund: Refund) -> str: ...
```

`app/src/refundButton.ts`

```ts
export async function requestRefund(orderId: number, amount: number, method: PaymentMethod): Promise<string | null>
```

`payments/orm.py`

```python
class RefundEntryRow(Base):
    __tablename__ = "refund_entries"
    id: Mapped[int]
    payment_id: Mapped[int]
    gateway_ref: Mapped[str]
    reason: Mapped[str | None]
    settled: Mapped[bool]
    # ix_refund_entries_open on gateway_ref, where not settled
```

## Migration

One revision creates `refund_entries` and adds `payments.refunded_cents` with a server default
of 0, so the table is never rewritten.

## Planned flows

### Refund an order

```mermaid
sequenceDiagram
  autonumber
  participant client
  participant view as orders.views.RefundView
  participant svc as orders.services
  participant gw as payments.gateway
  participant db as Postgres
  client->>view: POST /orders/{id}/refund
  view->>svc: refund_order(order_id, amount, reason)
  svc->>db: Order.objects.get
  svc->>gw: refund(charge_id, amount, reason)
  svc->>db: Refund.objects.create
  svc-)svc: notify_customer.send (queue)
  view-->>client: 201 {refund}
```
