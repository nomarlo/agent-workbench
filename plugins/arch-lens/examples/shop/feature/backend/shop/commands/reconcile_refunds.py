"""Run nightly: python -m shop.commands.reconcile_refunds"""

import os

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from shop.payments.services import ReconcileRefunds
from shop.payments.sql_ledger import SqlRefundLedger


def main():
    with Session(create_engine(os.environ["DATABASE_URL"])) as session:
        settled = ReconcileRefunds(ledger=SqlRefundLedger(session)).run()
    print(f"settled {settled} refunds")


if __name__ == "__main__":
    main()
