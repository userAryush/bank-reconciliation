from dataclasses import dataclass

from reconciler.decision import Decision
from reconciler.erp_client import (
    BookingResult,
    ERPAuthError,
    ERPError,
    make_idempotency_key,
)
from reconciler.models import Transaction


@dataclass
class BookingError:
    invoice_number: str
    message: str
    error_type: str = "ERPError"


@dataclass
class BookingOutcome:
    row_number: int
    status: str
    results: list[BookingResult]
    errors: list[BookingError]


def book_decision(client, tx: Transaction, decision: Decision) -> BookingOutcome:
    if decision.action != "auto_book":
        raise ValueError("Only auto_book decisions can be sent to the ERP.")

    results: list[BookingResult] = []
    errors: list[BookingError] = []

    for invoice_number, amount in decision.amounts_applied.items():
        try:
            result = client.book_payment(
                invoice_number=invoice_number,
                amount=amount,
                reference=tx.reference_text,
                idempotency_key=make_idempotency_key(tx, invoice_number),
            )
            results.append(result)
        except ERPAuthError:
            raise
        except ERPError as exc:
            errors.append(
                BookingError(
                    invoice_number=invoice_number,
                    message=str(exc),
                    error_type=type(exc).__name__,
                )
            )

    if errors:
        status = "partially_booked" if results else "failed"
    elif results and all(not result.created for result in results):
        status = "already_booked"
    elif results:
        status = "booked"
    else:
        status = "failed"
        errors.append(
            BookingError(
                invoice_number="",
                message="Auto-book decision contains no invoice amounts.",
            )
        )

    return BookingOutcome(
        row_number=tx.row_number,
        status=status,
        results=results,
        errors=errors,
    )
