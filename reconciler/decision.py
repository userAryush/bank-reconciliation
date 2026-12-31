from dataclasses import dataclass
from decimal import Decimal
from typing import Iterable

from reconciler.invoices import Invoice
from reconciler.matching.matcher import CONFIDENCE_HIGH, MatchResult
from reconciler.models import Transaction


@dataclass
class Decision:
    row_number: int
    action: str
    invoice_numbers: list[str]
    amounts_applied: dict[str, Decimal]
    reason: str
    source_method: str


def _collapse_whitespace(value: str) -> str:
    return " ".join(value.split())


def decide_all(
    transactions: Iterable[Transaction],
    match_results: Iterable[MatchResult],
    invoices: list[Invoice],
    *,
    force_review_for_llm: bool = True,
    method: str = "rules",
) -> list[Decision]:
    ordered_transactions = sorted(
        list(transactions), key=lambda transaction: transaction.row_number
    )
    matches = {
        match.row_number: match
        for match in match_results
    }
    running_balances = {
        invoice.invoice_number: invoice.balance
        for invoice in invoices
    }
    seen_keys: dict[tuple[object, ...], int] = {}
    decisions: list[Decision] = []

    for transaction in ordered_transactions:
        key = (
            transaction.booking_date,
            transaction.payer_name,
            _collapse_whitespace(transaction.reference_text),
            transaction.amount,
        )
        if key in seen_keys:
            earlier_row = seen_keys[key]
            decisions.append(
                Decision(
                    row_number=transaction.row_number,
                    action="reject_duplicate",
                    invoice_numbers=[],
                    amounts_applied={},
                    reason=f"duplicate of earlier row {earlier_row}",
                    source_method=method,
                )
            )
            continue
        seen_keys[key] = transaction.row_number

        if force_review_for_llm and method == "llm":
            decisions.append(
                Decision(
                    row_number=transaction.row_number,
                    action="review",
                    invoice_numbers=[],
                    amounts_applied={},
                    reason="extracted by LLM fallback",
                    source_method=method,
                )
            )
            continue

        match = matches.get(transaction.row_number)
        if (
            match is None
            or not match.invoice_numbers
            or match.candidates
        ):
            decisions.append(
                Decision(
                    row_number=transaction.row_number,
                    action="review",
                    invoice_numbers=[],
                    amounts_applied={},
                    reason="no match or ambiguous match",
                    source_method=method,
                )
            )
            continue

        if match.confidence < CONFIDENCE_HIGH:
            decisions.append(
                Decision(
                    row_number=transaction.row_number,
                    action="review",
                    invoice_numbers=list(match.invoice_numbers),
                    amounts_applied={},
                    reason=f"low confidence match ({match.confidence:.2f})",
                    source_method=method,
                )
            )
            continue

        if match.amount_status in {"partial", "over", "mismatch", "unknown"}:
            if match.amount_status == "partial":
                reason = (
                    f"partial payment of {transaction.amount}; "
                    "remaining balance requires review"
                )
            else:
                reason = f"amount status requires review: {match.amount_status}"
            decisions.append(
                Decision(
                    row_number=transaction.row_number,
                    action="review",
                    invoice_numbers=list(match.invoice_numbers),
                    amounts_applied={},
                    reason=reason,
                    source_method=method,
                )
            )
            continue

        matched_numbers = list(match.invoice_numbers)
        if any(
            number not in running_balances or running_balances[number] == 0
            for number in matched_numbers
        ):
            decisions.append(
                Decision(
                    row_number=transaction.row_number,
                    action="review",
                    invoice_numbers=matched_numbers,
                    amounts_applied={},
                    reason="matched invoice has no remaining balance",
                    source_method=method,
                )
            )
            continue

        remaining_sum = sum(
            (running_balances[number] for number in matched_numbers),
            Decimal("0"),
        )
        if transaction.amount > remaining_sum:
            decisions.append(
                Decision(
                    row_number=transaction.row_number,
                    action="review",
                    invoice_numbers=matched_numbers,
                    amounts_applied={},
                    reason="payment amount exceeds remaining balances",
                    source_method=method,
                )
            )
            continue

        amounts_applied: dict[str, Decimal] = {}
        if len(matched_numbers) == 1:
            invoice_number = matched_numbers[0]
            amounts_applied[invoice_number] = transaction.amount
            running_balances[invoice_number] -= transaction.amount
        else:
            for invoice_number in matched_numbers:
                applied = running_balances[invoice_number]
                amounts_applied[invoice_number] = applied
                running_balances[invoice_number] -= applied

        decisions.append(
            Decision(
                row_number=transaction.row_number,
                action="auto_book",
                invoice_numbers=matched_numbers,
                amounts_applied=amounts_applied,
                reason="matched invoice and amount",
                source_method=method,
            )
        )

    return decisions
