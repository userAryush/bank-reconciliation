import csv
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from reconciler.models import Transaction
from reconciler.parsers.csv_parser import (
    parse_bank_csv,
    parse_german_amount,
    parse_german_date,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1.234,56", Decimal("1234.56")),
        ("500,00", Decimal("500.00")),
        ("0,99", Decimal("0.99")),
        ("-45,10", Decimal("-45.10")),
        ("1.234.567,89", Decimal("1234567.89")),
        (" 12,50 ", Decimal("12.50")),
        ("12,50 EUR", Decimal("12.50")),
        ("12,50 €", Decimal("12.50")),
    ],
)
def test_parse_german_amount_valid(value: str, expected: Decimal) -> None:
    assert parse_german_amount(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("+1.482,27 EUR", Decimal("1482.27")),
        ("+500,00", Decimal("500.00")),
        ("+ 12,50 €", Decimal("12.50")),
        (" +0,99 ", Decimal("0.99")),
    ],
)
def test_parse_german_amount_leading_plus_valid(
    value: str, expected: Decimal
) -> None:
    assert parse_german_amount(value) == expected


@pytest.mark.parametrize("value", ["", "abc", "12,5,0"])
def test_parse_german_amount_invalid(value: str) -> None:
    with pytest.raises(ValueError, match="amount|Amount|Invalid"):
        parse_german_amount(value)


@pytest.mark.parametrize("value", ["++5,00", "+-5,00", "-+5,00", "+"])
def test_parse_german_amount_leading_sign_invalid(value: str) -> None:
    with pytest.raises(ValueError, match="amount|Amount|Invalid"):
        parse_german_amount(value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("02.01.2025", date(2025, 1, 2)),
        ("31.12.2025", date(2025, 12, 31)),
    ],
)
def test_parse_german_date_valid(value: str, expected: date) -> None:
    assert parse_german_date(value) == expected


@pytest.mark.parametrize("value", ["31.02.2025", "2.01.2025", "not a date"])
def test_parse_german_date_invalid(value: str) -> None:
    with pytest.raises(ValueError, match="Invalid German date"):
        parse_german_date(value)


def test_transaction_strips_strings_and_rejects_empty_payer_or_zero_amount() -> None:
    transaction = Transaction(
        row_number=1,
        booking_date=date(2025, 1, 2),
        payer_name="  Payer  ",
        reference_text="  Invoice  ",
        amount=Decimal("1.00"),
    )
    assert transaction.payer_name == "Payer"
    assert transaction.reference_text == "Invoice"

    with pytest.raises(ValidationError):
        Transaction(
            row_number=1,
            booking_date=date(2025, 1, 2),
            payer_name="  ",
            reference_text="Invoice",
            amount=Decimal("1.00"),
        )
    with pytest.raises(ValidationError):
        Transaction(
            row_number=1,
            booking_date=date(2025, 1, 2),
            payer_name="Payer",
            reference_text="Invoice",
            amount=Decimal("0"),
        )


def test_parse_bank_csv_rejects_bad_row_and_parses_remaining_rows(tmp_path) -> None:
    csv_path = tmp_path / "transactions.csv"
    csv_path.write_text(
        "Buchungstag;Auftraggeber;Verwendungszweck;Betrag\n"
        "01.01.2025;Good Payer;Invoice 1;10,00\n"
        "31.02.2025;Bad Payer;Invoice 2;20,00\n"
        "03.01.2025;Other Payer;Invoice 3;30,00\n",
        encoding="utf-8",
    )

    result = parse_bank_csv(csv_path)

    assert [transaction.row_number for transaction in result.transactions] == [1, 3]
    assert len(result.rejects) == 1
    assert result.rejects[0]["row_number"] == 2
    assert result.rejects[0]["raw_row"]["Auftraggeber"] == "Bad Payer"
    assert "Invalid German date" in result.rejects[0]["error"]


def test_parse_bank_csv_requires_columns(tmp_path) -> None:
    csv_path = tmp_path / "missing-column.csv"
    csv_path.write_text(
        "Buchungstag;Auftraggeber;Betrag\n01.01.2025;Payer;10,00\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Verwendungszweck"):
        parse_bank_csv(csv_path)


def test_parse_bank_statement_integration() -> None:
    csv_path = "data/output/bank_statement.csv"
    result = parse_bank_csv(csv_path)

    assert len(result.transactions) == 120
    assert result.rejects == []
    assert [transaction.row_number for transaction in result.transactions] == list(range(1, 121))

    with open(csv_path, encoding="utf-8-sig", newline="") as bank_file:
        independent_total = sum(
            (
                Decimal(row["Betrag"].replace(".", "").replace(",", "."))
                for row in csv.DictReader(bank_file, delimiter=";")
            ),
            Decimal("0"),
        )
    parsed_total = sum(
        (transaction.amount for transaction in result.transactions), Decimal("0")
    )
    assert parsed_total == independent_total
