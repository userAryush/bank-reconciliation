import csv
from datetime import date
from decimal import Decimal
from pathlib import Path

from reconciler.invoices import load_invoices_csv
from reconciler.matching.matcher import (
    CONFIDENCE_HIGH,
    match_all,
    match_transaction,
)
from reconciler.matching.names import name_similarity, normalize_name
from reconciler.matching.references import extract_invoice_numbers
from reconciler.models import Transaction
from reconciler.invoices import Invoice
from reconciler.parsers.csv_parser import parse_bank_csv


def _invoice(
    number: str,
    customer_name: str,
    balance: str,
    customer_id: str = "CUST",
) -> Invoice:
    amount = Decimal(balance)
    return Invoice(
        invoice_number=number,
        customer_id=customer_id,
        customer_name=customer_name,
        amount=amount,
        balance=amount,
        due_date=date(2025, 1, 31),
    )


def _transaction(
    row_number: int,
    payer_name: str,
    reference_text: str,
    amount: str,
) -> Transaction:
    return Transaction(
        row_number=row_number,
        booking_date=date(2025, 1, 1),
        payer_name=payer_name,
        reference_text=reference_text,
        amount=Decimal(amount),
    )


def test_extract_invoice_numbers_one() -> None:
    assert extract_invoice_numbers("Rechnung INV-2025-0001") == ["INV-2025-0001"]


def test_extract_invoice_numbers_several() -> None:
    assert extract_invoice_numbers(
        "INV-2025-0001 und INV-2025-0002"
    ) == ["INV-2025-0001", "INV-2025-0002"]


def test_extract_invoice_numbers_none() -> None:
    assert extract_invoice_numbers("Keine Rechnungsnummer") == []


def test_extract_invoice_numbers_lower_case() -> None:
    assert extract_invoice_numbers("rechnung inv-2025-0042") == ["INV-2025-0042"]


def test_extract_invoice_numbers_repeated() -> None:
    assert extract_invoice_numbers(
        "INV-2025-0003 bezahlt, bitte INV-2025-0003 zuordnen"
    ) == ["INV-2025-0003"]


def test_normalize_name_mueller_variants_match() -> None:
    assert normalize_name("Müller GmbH") == normalize_name("Mueller Gmbh")
    assert normalize_name("Müller GmbH") == normalize_name("MÜLLER")


def test_normalize_name_partnership_variants_match() -> None:
    assert normalize_name("Schmidt u. Soehne AG") == normalize_name(
        "Schmidt & Söhne AG"
    )


def test_name_similarity_mueller_bau_is_higher() -> None:
    bau_score = name_similarity("Mueller Bau GmbH", "Müller Bau GmbH")
    metallbau_score = name_similarity(
        "Mueller Bau GmbH", "Müller Metallbau GmbH"
    )
    assert bau_score > metallbau_score


def test_match_exact_reference() -> None:
    invoice = _invoice("INV-2025-0001", "Müller GmbH", "100.00")
    transaction = _transaction(
        1, "Mueller GmbH", "Zahlung INV-2025-0001", "100.00"
    )

    result = match_transaction(transaction, [invoice])

    assert result.invoice_numbers == ["INV-2025-0001"]
    assert result.amount_status == "exact"
    assert result.confidence >= 0.90


def test_match_name_variation() -> None:
    invoice = _invoice("INV-2025-0002", "Müller Bau GmbH", "200.00")
    transaction = _transaction(
        2, "Mueller Bau", "INV-2025-0002", "200.00"
    )

    result = match_transaction(transaction, [invoice])

    assert result.invoice_numbers == ["INV-2025-0002"]
    assert result.name_score >= 0.85


def test_match_partial_payment() -> None:
    invoice = _invoice("INV-2025-0003", "Meyer GmbH", "300.00")
    transaction = _transaction(
        3, "Meyer GmbH", "INV-2025-0003", "250.00"
    )

    result = match_transaction(transaction, [invoice])

    assert result.amount_status == "partial"


def test_match_multi_invoice_sum_exact() -> None:
    invoices = [
        _invoice("INV-2025-0004", "Jäger AG", "161.99"),
        _invoice("INV-2025-0005", "Jäger AG", "5171.67"),
    ]
    transaction = _transaction(
        4,
        "Jaeger AG",
        "INV-2025-0004 INV-2025-0005",
        "5333.66",
    )

    result = match_transaction(transaction, invoices)

    assert result.invoice_numbers == ["INV-2025-0004", "INV-2025-0005"]
    assert result.amount_status == "sum_exact"


def test_match_reference_customer_conflict() -> None:
    invoice = _invoice("INV-2025-0006", "Schmidt GmbH", "100.00")
    transaction = _transaction(
        5, "Completely Different Payer", "INV-2025-0006", "100.00"
    )

    result = match_transaction(transaction, [invoice])

    assert result.confidence == 0.50


def test_match_missing_reference_unique_name_and_amount() -> None:
    invoice = _invoice("INV-2025-0007", "Fischer Stahlhandel GmbH", "5697.40")
    transaction = _transaction(
        6, "Fischer Stahlhandel", "Überweisung ohne Referenz", "5697.40"
    )

    result = match_transaction(transaction, [invoice])

    assert result.invoice_numbers == ["INV-2025-0007"]
    assert result.confidence == 0.60
    assert "name and amount" in result.reason


def test_match_missing_reference_ambiguous() -> None:
    invoices = [
        _invoice("INV-2025-0008", "Mueller Bau GmbH", "100.00"),
        _invoice("INV-2025-0009", "Müller Bau AG", "100.00"),
    ]
    transaction = _transaction(
        7, "Müller Bau", "Überweisung", "100.00"
    )

    result = match_transaction(transaction, invoices)

    assert result.invoice_numbers == []
    assert result.confidence == 0.40
    assert set(result.candidates) == {"INV-2025-0008", "INV-2025-0009"}


def test_match_no_match() -> None:
    invoice = _invoice("INV-2025-0010", "Meyer GmbH", "300.00")
    transaction = _transaction(
        8, "Unknown Payer", "Keine Referenz", "999.00"
    )

    result = match_transaction(transaction, [invoice])

    assert result.invoice_numbers == []
    assert result.amount_status == "unknown"
    assert result.confidence == 0.0


def test_match_all_returns_one_result_per_transaction() -> None:
    invoices = [_invoice("INV-2025-0011", "Meyer GmbH", "300.00")]
    transactions = [
        _transaction(1, "Meyer GmbH", "INV-2025-0011", "300.00"),
        _transaction(2, "Unknown", "none", "1.00"),
    ]

    results = match_all(transactions, invoices)

    assert [result.row_number for result in results] == [1, 2]


def test_real_files_exact_and_confident_wrong_invariants() -> None:
    project_root = Path(__file__).resolve().parents[1]
    output_dir = project_root / "data" / "output"
    transactions = parse_bank_csv(
        output_dir / "bank_statement.csv"
    ).transactions
    invoices = load_invoices_csv(output_dir / "open_invoices.csv")
    results = match_all(transactions, invoices)

    expected_by_row: dict[int, set[str]] = {}
    scenario_by_row: dict[int, str] = {}
    with (output_dir / "ground_truth.csv").open(
        "r", encoding="utf-8", newline=""
    ) as source:
        for row in csv.DictReader(source):
            tx_row = int(row["tx_row"])
            expected_by_row.setdefault(tx_row, set()).add(row["invoice_number"])
            scenario_by_row[tx_row] = row["scenario"]

    for result in results:
        if scenario_by_row.get(result.row_number) == "exact":
            assert set(result.invoice_numbers) == expected_by_row[
                result.row_number
            ]

    confident_wrong = [
        result
        for result in results
        if result.confidence >= CONFIDENCE_HIGH
        and set(result.invoice_numbers)
        != expected_by_row.get(result.row_number, set())
    ]
    assert confident_wrong == []
