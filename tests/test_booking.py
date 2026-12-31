from datetime import date
from decimal import Decimal

import httpx
import pytest

from reconciler.booking import book_decision
from reconciler.decision import Decision
from reconciler.erp_client import ERPAuthError, ERPClient
from reconciler.models import Transaction


def _transaction() -> Transaction:
    return Transaction(
        row_number=12,
        booking_date=date(2025, 2, 1),
        payer_name="Example GmbH",
        reference_text="Invoice INV-2025-0001 and INV-2025-0002",
        amount=Decimal("150.00"),
    )


def _decision(action: str = "auto_book") -> Decision:
    return Decision(
        row_number=12,
        action=action,
        invoice_numbers=["INV-2025-0001", "INV-2025-0002"],
        amounts_applied={
            "INV-2025-0001": Decimal("100.00"),
            "INV-2025-0002": Decimal("50.00"),
        },
        reason="test decision",
        source_method="rules",
    )


def _client(responses: list[httpx.Response]):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        response = responses[calls]
        calls += 1
        return response

    return ERPClient(
        "https://erp.example.test",
        "booking-test-token",
        wait_min=0,
        wait_max=0,
        transport=httpx.MockTransport(handler),
    )


def test_second_invoice_failure_returns_partially_booked_and_attempts_both() -> None:
    client = _client(
        [
            httpx.Response(201, json={"id": 1}),
            httpx.Response(400, json={"detail": "Invoice rejected."}),
        ]
    )

    outcome = book_decision(client, _transaction(), _decision())

    assert outcome.status == "partially_booked"
    assert len(outcome.results) == 1
    assert outcome.results[0].invoice_number == "INV-2025-0001"
    assert len(outcome.errors) == 1
    assert outcome.errors[0].invoice_number == "INV-2025-0002"
    assert "Invoice rejected" in outcome.errors[0].message


def test_fully_replayed_multi_invoice_booking_is_already_booked() -> None:
    client = _client(
        [
            httpx.Response(200, json={"id": 1}),
            httpx.Response(200, json={"id": 2}),
        ]
    )

    outcome = book_decision(client, _transaction(), _decision())

    assert outcome.status == "already_booked"
    assert len(outcome.results) == 2
    assert all(not result.created for result in outcome.results)
    assert outcome.errors == []


def test_non_auto_book_decision_raises_value_error() -> None:
    client = _client([])

    with pytest.raises(ValueError, match="Only auto_book"):
        book_decision(client, _transaction(), _decision(action="review"))


def test_auth_error_propagates_and_stops_before_next_invoice() -> None:
    client = _client(
        [
            httpx.Response(401, json={"detail": "Unauthorized"}),
            httpx.Response(201, json={"id": 2}),
        ]
    )

    with pytest.raises(ERPAuthError):
        book_decision(client, _transaction(), _decision())
