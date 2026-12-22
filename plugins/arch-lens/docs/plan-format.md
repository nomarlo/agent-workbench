# Plan format

arch-lens reads a plan written in plain markdown, before or alongside the code. Three
parts are recognised; each is optional, and everything else in the file is ignored, so
the plan stays a document written for people.

The example in [`examples/shop/feature/docs/plans/add-refunds.md`](../examples/shop/feature/docs/plans/add-refunds.md)
uses all of them.

## 1. Changes by layer

A table under a heading named `Changes by layer` (configurable as
`plan.changes_heading`). Every backticked token ending in `.py`, `.ts`, `.tsx`, `.js` or
`.jsx` is a file the plan will touch.

```markdown
## Changes by layer

| Layer | Files | Change |
|---|---|---|
| backend services | `orders/services.py` | new `refund_order` |
| web | `app/src/refundButton.ts` | `requestRefund` |
```

When the table names its file column (`Files`, `File`, `Path`…), only that column is read, so
a path quoted in the description is a reference, not a planned change. A row whose change
says *unchanged* is skipped. A row whose change starts with *delete* or *remove* plans a
deletion, and may name a folder (`orders/legacy/`).

These drive the comparison printed by an as-built run:

| Status | Meaning |
|---|---|
| **planned** | changed on the branch and declared here |
| **unplanned** | changed on the branch, not declared: scope the plan did not agree to |
| **missing** | declared, not present: a planned piece that was never built. For a deletion: the file is still there |

**Matching.** A path with a directory matches on whole path segments from the end:
`orders/views.py` matches `backend/shop/orders/views.py`, not `.../myorders/views.py`
or `.../serializers/views.py`. A bare filename matches on basename.

**Prefixes.** When the first column contains a key of `[plan.prefixes]`, its prefix is
prepended, so `orders/services.py` in a `backend …` row becomes
`backend/shop/orders/services.py`.

## 2. Planned flows

Any fenced ` ```mermaid ` block whose body starts with `sequenceDiagram`, labelled by
the one-line caption right above it, else by the nearest heading. They appear in the Flows
tab as `plan · <label>`, next to the
flows extracted from the code once it exists, so the planned path and the built path can
be read side by side.

## 3. Data model

Any python block with SQLAlchemy classes (a `__tablename__`) is compared with the models at
the merge-base, on type and nullability. Write only the columns the plan touches: one that is
left out is not read as dropped. A constraint can be a comment that starts with its name:

```python
class RefundEntryRow(Base):
    __tablename__ = "refund_entries"
    id: Mapped[int]
    reason: Mapped[str | None]
    # ix_refund_entries_open on gateway_ref, where not settled
```

A section headed `Migration`, `Data model`, `Database` or `Schema` is shown as text in the
same tab. A table that is changed on the branch counts as planned when a class declares it or
one of those sections names it in backticks.
