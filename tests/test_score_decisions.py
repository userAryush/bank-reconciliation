from datetime import date

from data.score_decisions import _canonicalize_ground_truth
from reconciler.models import Transaction


def test_canonicalize_ground_truth_moves_duplicate_record_to_last_row() -> None:
    transactions = [
        Transaction(
            row_number=row_number,
            booking_date=date(2025, 1, 1),
            payer_name="Example Ltd",
            reference_text="Invoice INV-2025-0001",
            amount="100.00",
        )
        for row_number in range(1, 4)
    ]
    records = [
        {
            "tx_row": "1",
            "invoice_number": "INV-2025-0001",
            "amount_applied": "100.00",
            "scenario": "duplicate",
            "expected_action": "reject_duplicate",
        },
        {
            "tx_row": "2",
            "invoice_number": "INV-2025-0001",
            "amount_applied": "100.00",
            "scenario": "exact",
            "expected_action": "auto_book",
        },
        {
            "tx_row": "3",
            "invoice_number": "INV-2025-0001",
            "amount_applied": "100.00",
            "scenario": "partial",
            "expected_action": "review",
        },
    ]

    canonical = _canonicalize_ground_truth(transactions, records)

    actions_by_row = {
        int(record["tx_row"]): record["expected_action"]
        for record in canonical
    }
    scenarios_by_row = {
        int(record["tx_row"]): record["scenario"]
        for record in canonical
    }
    assert actions_by_row == {
        1: "auto_book",
        2: "review",
        3: "reject_duplicate",
    }
    assert scenarios_by_row == {
        1: "exact",
        2: "partial",
        3: "duplicate",
    }
