import csv
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel


class Invoice(BaseModel):
    invoice_number: str
    customer_id: str | None = None
    customer_name: str
    amount: Decimal
    balance: Decimal
    due_date: date


def load_invoices_csv(path: str | Path) -> list[Invoice]:
    invoices: list[Invoice] = []
    with Path(path).open("r", encoding="utf-8", newline="") as source:
        reader = csv.DictReader(source)
        for row in reader:
            amount = Decimal(row["amount_eur"])
            invoices.append(
                Invoice(
                    invoice_number=row["invoice_number"].strip(),
                    customer_id=row["customer_id"].strip(),
                    customer_name=row["customer_name"].strip(),
                    amount=amount,
                    balance=amount,
                    due_date=datetime.strptime(
                        row["due_date"].strip(), "%Y-%m-%d"
                    ).date(),
                )
            )
    return invoices
