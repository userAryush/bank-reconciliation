import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from data.generate_pdfs import generate_pdfs
from reconciler.models import Transaction
from reconciler.parsers.csv_parser import ParseResult, parse_bank_csv
from reconciler.parsers.errors import UnsupportedLayoutError
from reconciler.parsers.pdf_parser import check_control_totals, parse_bank_pdf


def _transaction(amount: str = "1234.56") -> Transaction:
    return Transaction(
        row_number=1,
        booking_date=date(2025, 1, 2),
        payer_name="Example GmbH",
        reference_text="Invoice 123",
        amount=Decimal(amount),
    )


def test_layout_a_matches_csv_parse_and_control_totals(tmp_path: Path) -> None:
    csv_path = Path("data/output/bank_statement.csv")
    table_pdf, _ = generate_pdfs(csv_path, tmp_path)

    pdf_result = parse_bank_pdf(table_pdf)
    csv_result = parse_bank_csv(csv_path)

    assert isinstance(csv_result, ParseResult)
    assert len(pdf_result.transactions) == 120
    assert pdf_result.rejects == []
    assert pdf_result.warnings == []
    assert csv_result.warnings == []
    assert [transaction.row_number for transaction in pdf_result.transactions] == list(
        range(1, 121)
    )
    assert len(csv_result.transactions) == len(pdf_result.transactions)
    for pdf_transaction, csv_transaction in zip(
        pdf_result.transactions, csv_result.transactions
    ):
        assert pdf_transaction.row_number == csv_transaction.row_number
        assert pdf_transaction.booking_date == csv_transaction.booking_date
        assert pdf_transaction.amount == csv_transaction.amount
        assert re.sub(r"\s+", " ", pdf_transaction.payer_name).strip() == re.sub(
            r"\s+", " ", csv_transaction.payer_name
        ).strip()
        assert re.sub(r"\s+", " ", pdf_transaction.reference_text).strip() == re.sub(
            r"\s+", " ", csv_transaction.reference_text
        ).strip()


def test_layout_b_is_not_a_supported_table_pdf(tmp_path: Path) -> None:
    _, block_pdf = generate_pdfs(Path("data/output/bank_statement.csv"), tmp_path)

    with pytest.raises(UnsupportedLayoutError, match="recognizable bank transaction table"):
        parse_bank_pdf(block_pdf)


def test_check_control_totals_match() -> None:
    transactions = [_transaction("1234.56"), _transaction("10.00")]

    assert check_control_totals(
        "Anzahl Buchungen: 2\nSumme Eingänge: 1.244,56 EUR",
        transactions,
    ) == []


def test_check_control_totals_wrong_count() -> None:
    warnings = check_control_totals(
        "Anzahl Buchungen: 3\nSumme Eingänge: 1.244,56 EUR",
        [_transaction("1234.56"), _transaction("10.00")],
    )

    assert len(warnings) == 1
    assert "Booking count mismatch" in warnings[0]


def test_check_control_totals_wrong_sum() -> None:
    warnings = check_control_totals(
        "Anzahl Buchungen: 2\nSumme Eingänge: 1.244,57 EUR",
        [_transaction("1234.56"), _transaction("10.00")],
    )

    assert len(warnings) == 1
    assert "Amount total mismatch" in warnings[0]


def test_check_control_totals_missing() -> None:
    assert check_control_totals("No totals on this page.", [_transaction()]) == [
        "no control totals found"
    ]
