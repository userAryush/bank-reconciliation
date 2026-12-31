import csv
from datetime import date
from decimal import Decimal
from pathlib import Path

from reconciler.decision import decide_all
from reconciler.invoices import Invoice, load_invoices_csv
from reconciler.matching.matcher import MatchResult, match_all
from reconciler.models import Transaction
from reconciler.parsers.csv_parser import parse_bank_csv


def _invoice(
    number: str,
    balance: str,
    name: str = "Müller GmbH",
) -> Invoice:
    amount = Decimal(balance)
    return Invoice(
        invoice_number=number,
        customer_id="CUST-1",
        customer_name=name,
        amount=amount,
        balance=amount,
        due_date=date(2025, 1, 31),
    )


def _transaction(
    row_number: int,
    amount: str,
    *,
    reference: str = "INV-2025-0001",
    payer: str = "Müller GmbH",
    booking_date: date = date(2025, 1, 1),
) -> Transaction:
    return Transaction(
        row_number=row_number,
        booking_date=booking_date,
        payer_name=payer,
        reference_text=reference,
        amount=Decimal(amount),
    )


def _match(
    row_number: int,
    numbers: list[str],
    *,
    confidence: float = 0.98,
    amount_status: str = "exact",
    candidates: list[str] | None = None,
) -> MatchResult:
    return MatchResult(
        row_number=row_number,
        invoice_numbers=numbers,
        confidence=confidence,
        amount_status=amount_status,
        name_score=0.98,
        reason="test match",
        candidates=candidates or [],
    )


def test_exact_match_auto_books_and_reduces_balance() -> None:
    invoice = _invoice("INV-2025-0001", "100.00")
    transaction = _transaction(1, "100.00")
    decisions = decide_all(
        [transaction],
        [_match(1, ["INV-2025-0001"])],
        [invoice],
    )

    assert decisions[0].action == "auto_book"
    assert decisions[0].amounts_applied == {
        "INV-2025-0001": Decimal("100.00")
    }


def test_second_payment_after_full_auto_booking_goes_to_review() -> None:
    invoice = _invoice("INV-2025-0001", "100.00")
    transactions = [
        _transaction(1, "100.00", booking_date=date(2025, 1, 1)),
        _transaction(
            2,
            "100.00",
            reference="Rechnung INV-2025-0001",
            booking_date=date(2025, 1, 2),
        ),
    ]
    matches = [
        _match(1, ["INV-2025-0001"]),
        _match(2, ["INV-2025-0001"]),
    ]

    decisions = decide_all(transactions, matches, [invoice])

    assert decisions[0].action == "auto_book"
    assert decisions[1].action == "review"


def test_partial_payment_goes_to_review() -> None:
    invoice = _invoice("INV-2025-0001", "100.00")
    transaction = _transaction(1, "40.00")

    decisions = decide_all(
        [transaction],
        [_match(1, ["INV-2025-0001"], amount_status="partial")],
        [invoice],
    )

    assert decisions[0].action == "review"
    assert "40.00" in decisions[0].reason


def test_exact_duplicate_of_partial_is_rejected() -> None:
    invoice = _invoice("INV-2025-0001", "100.00")
    transactions = [
        _transaction(1, "40.00"),
        _transaction(2, "40.00"),
    ]
    matches = [
        _match(1, ["INV-2025-0001"], amount_status="partial"),
        _match(2, ["INV-2025-0001"], amount_status="partial"),
    ]

    decisions = decide_all(transactions, matches, [invoice])

    assert decisions[0].action == "review"
    assert decisions[1].action == "reject_duplicate"
    assert "1" in decisions[1].reason


def test_duplicate_of_exact_match_is_rejected() -> None:
    invoice = _invoice("INV-2025-0001", "100.00")
    transactions = [
        _transaction(1, "100.00"),
        _transaction(2, "100.00"),
    ]
    matches = [
        _match(1, ["INV-2025-0001"]),
        _match(2, ["INV-2025-0001"]),
    ]

    decisions = decide_all(transactions, matches, [invoice])

    assert decisions[0].action == "auto_book"
    assert decisions[1].action == "reject_duplicate"


def test_different_dates_are_not_duplicates() -> None:
    invoice = _invoice("INV-2025-0001", "100.00")
    transactions = [
        _transaction(1, "100.00", booking_date=date(2025, 1, 1)),
        _transaction(2, "100.00", booking_date=date(2025, 1, 2)),
    ]
    matches = [
        _match(1, ["INV-2025-0001"]),
        _match(2, ["INV-2025-0001"]),
    ]

    decisions = decide_all(transactions, matches, [invoice])

    assert decisions[0].action == "auto_book"
    assert decisions[1].action == "review"


def test_low_confidence_goes_to_review() -> None:
    invoice = _invoice("INV-2025-0001", "100.00")
    transaction = _transaction(1, "100.00")

    decisions = decide_all(
        [transaction],
        [_match(1, ["INV-2025-0001"], confidence=0.80)],
        [invoice],
    )

    assert decisions[0].action == "review"


def test_ambiguous_match_goes_to_review() -> None:
    transaction = _transaction(1, "100.00")
    decisions = decide_all(
        [transaction],
        [
            _match(
                1,
                [],
                confidence=0.40,
                candidates=["INV-2025-0001", "INV-2025-0002"],
            )
        ],
        [_invoice("INV-2025-0001", "100.00")],
    )

    assert decisions[0].action == "review"


def test_llm_source_review_defaults_and_can_be_disabled() -> None:
    invoice = _invoice("INV-2025-0001", "100.00")
    transaction = _transaction(1, "100.00")
    match = _match(1, ["INV-2025-0001"])

    review_decision = decide_all(
        [transaction],
        [match],
        [invoice],
        method="llm",
    )[0]
    auto_decision = decide_all(
        [transaction],
        [match],
        [invoice],
        force_review_for_llm=False,
        method="llm",
    )[0]

    assert review_decision.action == "review"
    assert "LLM" in review_decision.reason
    assert auto_decision.action == "auto_book"


def test_input_invoices_are_unchanged() -> None:
    invoice = _invoice("INV-2025-0001", "100.00")
    original_balance = invoice.balance
    transaction = _transaction(1, "100.00")

    decide_all(
        [transaction],
        [_match(1, ["INV-2025-0001"])],
        [invoice],
    )

    assert invoice.balance == original_balance


def test_every_decision_has_reason() -> None:
    transaction = _transaction(1, "100.00")
    decisions = decide_all(
        [transaction],
        [_match(1, [], confidence=0.0)],
        [_invoice("INV-2025-0001", "100.00")],
    )

    assert decisions[0].reason


def test_over_payment_is_never_auto_booked() -> None:
    invoice = _invoice("INV-2025-0001", "100.00")
    transaction = _transaction(1, "150.00")

    decisions = decide_all(
        [transaction],
        [_match(1, ["INV-2025-0001"], amount_status="over")],
        [invoice],
    )

    assert decisions[0].action == "review"


def test_real_files_zero_wrong_auto_books() -> None:
    project_root = Path(__file__).resolve().parents[1]
    output_dir = project_root / "data" / "output"
    transactions = parse_bank_csv(
        output_dir / "bank_statement.csv"
    ).transactions
    invoices = load_invoices_csv(output_dir / "open_invoices.csv")
    matches = match_all(transactions, invoices)
    decisions = decide_all(transactions, matches, invoices)

    expected_actions: dict[int, str] = {}
    expected_invoices: dict[int, set[str]] = {}
    expected_amounts: dict[int, dict[str, Decimal]] = {}
    scenarios: dict[int, str] = {}
    with (output_dir / "ground_truth.csv").open(
        "r", encoding="utf-8", newline=""
    ) as source:
        for row in csv.DictReader(source):
            tx_row = int(row["tx_row"])
            expected_actions[tx_row] = row["expected_action"]
            scenarios[tx_row] = row["scenario"]
            expected_invoices.setdefault(tx_row, set()).add(
                row["invoice_number"]
            )
            expected_amounts.setdefault(tx_row, {})[
                row["invoice_number"]
            ] = Decimal(row["amount_applied"])

    wrong_auto_books = [
        decision
        for decision in decisions
        if decision.action == "auto_book"
        and scenarios.get(decision.row_number) != "duplicate"
        and (
            expected_actions.get(decision.row_number) != "auto_book"
            or set(decision.invoice_numbers)
            != expected_invoices.get(decision.row_number, set())
            or decision.amounts_applied
            != expected_amounts.get(decision.row_number, {})
        )
    ]

    assert wrong_auto_books == []
