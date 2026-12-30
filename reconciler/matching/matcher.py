from dataclasses import dataclass
from decimal import Decimal

from reconciler.invoices import Invoice
from reconciler.matching.names import name_similarity
from reconciler.matching.references import extract_invoice_numbers
from reconciler.models import Transaction


NAME_MATCH_THRESHOLD = 0.85
NAME_CONFLICT_THRESHOLD = 0.60
CONFIDENCE_HIGH = 0.90


@dataclass
class MatchResult:
    row_number: int
    invoice_numbers: list[str]
    confidence: float
    amount_status: str
    name_score: float
    reason: str
    candidates: list[str]


def match_transaction(
    tx: Transaction, invoices: list[Invoice]
) -> MatchResult:
    known_by_number = {
        invoice.invoice_number.upper(): invoice for invoice in invoices
    }
    known_numbers = [
        number
        for number in extract_invoice_numbers(tx.reference_text)
        if number in known_by_number
    ]

    if known_numbers:
        known_invoices = [known_by_number[number] for number in known_numbers]
        name_score = max(
            name_similarity(tx.payer_name, invoice.customer_name)
            for invoice in known_invoices
        )
        if name_score >= NAME_MATCH_THRESHOLD:
            confidence = 0.98
        elif name_score >= NAME_CONFLICT_THRESHOLD:
            confidence = 0.80
        else:
            confidence = 0.50

        if len(known_invoices) == 1:
            balance = known_invoices[0].balance
            if tx.amount == balance:
                amount_status = "exact"
            elif tx.amount < balance:
                amount_status = "partial"
            else:
                amount_status = "over"
            reason = f"matched reference {known_numbers[0]}"
        else:
            total_balance = sum(
                (invoice.balance for invoice in known_invoices),
                Decimal("0"),
            )
            amount_status = (
                "sum_exact" if tx.amount == total_balance else "mismatch"
            )
            reason = "matched multiple references"

        return MatchResult(
            row_number=tx.row_number,
            invoice_numbers=known_numbers,
            confidence=confidence,
            amount_status=amount_status,
            name_score=name_score,
            reason=reason,
            candidates=[],
        )

    name_amount_matches = [
        invoice
        for invoice in invoices
        if name_similarity(tx.payer_name, invoice.customer_name)
        >= NAME_MATCH_THRESHOLD
        and invoice.balance == tx.amount
    ]

    if len(name_amount_matches) == 1:
        invoice = name_amount_matches[0]
        return MatchResult(
            row_number=tx.row_number,
            invoice_numbers=[invoice.invoice_number],
            confidence=0.60,
            amount_status="exact",
            name_score=name_similarity(tx.payer_name, invoice.customer_name),
            reason="matched by name and amount",
            candidates=[],
        )
    if len(name_amount_matches) > 1:
        return MatchResult(
            row_number=tx.row_number,
            invoice_numbers=[],
            confidence=0.40,
            amount_status="exact",
            name_score=max(
                name_similarity(tx.payer_name, invoice.customer_name)
                for invoice in name_amount_matches
            ),
            reason="ambiguous name and amount match",
            candidates=[
                invoice.invoice_number for invoice in name_amount_matches
            ],
        )

    return MatchResult(
        row_number=tx.row_number,
        invoice_numbers=[],
        confidence=0.0,
        amount_status="unknown",
        name_score=0.0,
        reason="no matching invoice",
        candidates=[],
    )


def match_all(
    transactions: list[Transaction], invoices: list[Invoice]
) -> list[MatchResult]:
    return [
        match_transaction(transaction, invoices)
        for transaction in transactions
    ]
