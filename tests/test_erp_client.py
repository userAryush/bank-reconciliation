import json
from datetime import date
from decimal import Decimal

import httpx
import pytest

from reconciler.erp_client import (
    BookingResult,
    ERPAuthError,
    ERPClient,
    ERPError,
    ERPRejectedError,
    ERPUnavailableError,
    make_idempotency_key,
)
from reconciler.models import Transaction


TOKEN = "test-token-secret"


def _client(handler, **kwargs) -> tuple[ERPClient, list[httpx.Request]]:
    requests: list[httpx.Request] = []

    def capture(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    client = ERPClient(
        "https://erp.example.test",
        TOKEN,
        wait_min=0,
        wait_max=0,
        transport=httpx.MockTransport(capture),
        **kwargs,
    )
    return client, requests


def _payment_response(
    status_code: int,
    *,
    detail: str | None = None,
    payment_id: int = 27,
) -> httpx.Response:
    payload = {"id": payment_id}
    if detail is not None:
        payload = {"detail": detail}
    return httpx.Response(status_code, json=payload)


def _transaction(
    *,
    row_number: int = 1,
    booking_date: date = date(2025, 1, 2),
    payer_name: str = "Müller GmbH",
    reference_text: str = "Invoice INV-2025-0001",
    amount: str = "100.00",
) -> Transaction:
    return Transaction(
        row_number=row_number,
        booking_date=booking_date,
        payer_name=payer_name,
        reference_text=reference_text,
        amount=Decimal(amount),
    )


def test_201_creates_booking_result() -> None:
    client, _ = _client(lambda _: _payment_response(201))

    result = client.book_payment(
        "INV-2025-0001",
        Decimal("100.00"),
        "test",
        "key-1",
    )

    assert result == BookingResult(
        created=True,
        payment_id=27,
        status_code=201,
        invoice_number="INV-2025-0001",
        amount=Decimal("100.00"),
    )


def test_200_is_idempotent_replay() -> None:
    client, _ = _client(lambda _: _payment_response(200))

    result = client.book_payment(
        "INV-2025-0001", Decimal("100.00"), "test", "key-1"
    )

    assert result.created is False
    assert result.status_code == 200


def test_503_then_201_retries_same_key_and_body() -> None:
    responses = iter([_payment_response(503), _payment_response(201)])
    client, requests = _client(lambda _: next(responses), max_attempts=2)

    result = client.book_payment(
        "INV-2025-0001", Decimal("12.50"), "reference", "same-key"
    )

    assert result.created
    assert len(requests) == 2
    assert requests[0].content == requests[1].content
    assert json.loads(requests[0].content)["idempotency_key"] == "same-key"


def test_429_is_retried() -> None:
    responses = iter([_payment_response(429), _payment_response(201)])
    client, requests = _client(lambda _: next(responses), max_attempts=2)

    result = client.book_payment(
        "INV-2025-0001", Decimal("12.50"), "reference", "key-1"
    )

    assert result.created
    assert len(requests) == 2


def test_timeout_then_success_is_retried() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ReadTimeout("timed out", request=request)
        return _payment_response(201)

    client, requests = _client(handler, max_attempts=2)

    result = client.book_payment(
        "INV-2025-0001", Decimal("12.50"), "reference", "key-1"
    )

    assert result.created
    assert len(requests) == 2


def test_400_is_not_retried_and_preserves_server_message() -> None:
    client, requests = _client(
        lambda _: _payment_response(400, detail="Invoice is already paid.")
    )

    with pytest.raises(ERPRejectedError, match="Invoice is already paid") as error:
        client.book_payment(
            "INV-2025-0001", Decimal("12.50"), "reference", "key-1"
        )

    assert error.value.status_code == 400
    assert len(requests) == 1


def test_401_is_auth_error_without_token_leak() -> None:
    client, requests = _client(lambda _: _payment_response(401))

    with pytest.raises(ERPAuthError) as error:
        client.book_payment(
            "INV-2025-0001", Decimal("12.50"), "reference", "key-1"
        )

    assert len(requests) == 1
    assert TOKEN not in str(error.value)
    assert requests[0].headers["Authorization"] == f"Token {TOKEN}"


def test_retries_exhausted_raise_unavailable() -> None:
    client, requests = _client(
        lambda _: _payment_response(503),
        max_attempts=3,
    )

    with pytest.raises(ERPUnavailableError) as error:
        client.book_payment(
            "INV-2025-0001", Decimal("12.50"), "reference", "key-1"
        )

    assert len(requests) == 3
    assert TOKEN not in str(error.value)


def test_amount_is_sent_as_string_and_token_header_is_present() -> None:
    client, requests = _client(lambda _: _payment_response(201))

    client.book_payment(
        "INV-2025-0001", Decimal("12.50"), "reference", "key-1"
    )

    request = requests[0]
    assert request.headers["Authorization"] == f"Token {TOKEN}"
    body = json.loads(request.content)
    assert body["idempotency_key"] == "key-1"
    assert body["amount"] == "12.50"


def test_rejected_server_message_redacts_token() -> None:
    client, _ = _client(
        lambda _: _payment_response(400, detail=f"bad input {TOKEN}")
    )

    with pytest.raises(ERPRejectedError) as error:
        client.book_payment(
            "INV-2025-0001", Decimal("12.50"), "reference", "key-1"
        )

    assert TOKEN not in str(error.value)


@pytest.mark.parametrize("paginated", [False, True])
def test_fetch_unpaid_invoices_supports_plain_and_paginated_lists(
    paginated: bool,
) -> None:
    invoice = {
        "id": 9,
        "invoice_number": "INV-2025-0001",
        "customer": 42,
        "customer_name": "Müller GmbH",
        "amount": "100.00",
        "amount_paid": "25.00",
        "balance": "75.00",
        "due_date": "2025-01-31",
        "status": "partially_paid",
    }

    if paginated:
        responses = iter(
            [
                httpx.Response(
                    200,
                    json={
                        "results": [invoice],
                        "next": "/api/invoices/?status=unpaid&page=2",
                    },
                ),
                httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                **invoice,
                                "invoice_number": "INV-2025-0002",
                                "balance": "20.00",
                            }
                        ],
                        "next": None,
                    },
                ),
            ]
        )
        client, requests = _client(lambda _: next(responses))
    else:
        client, requests = _client(lambda _: httpx.Response(200, json=[invoice]))

    invoices = client.fetch_unpaid_invoices()

    assert invoices[0].customer_id is None
    assert invoices[0].customer_name == "Müller GmbH"
    assert invoices[0].amount == Decimal("100.00")
    assert invoices[0].balance == Decimal("75.00")
    assert len(invoices) == (2 if paginated else 1)
    assert requests[0].url.path == "/api/invoices/"
    assert requests[0].url.query == b"status=unpaid"


def test_from_env_requires_url_and_token(monkeypatch) -> None:
    monkeypatch.delenv("ERP_URL", raising=False)
    monkeypatch.delenv("ERP_TOKEN", raising=False)

    with pytest.raises(ERPError, match="ERP_URL, ERP_TOKEN"):
        ERPClient.from_env()


def test_idempotency_key_is_stable_and_ignores_row_number_text_whitespace_case() -> None:
    first = _transaction(row_number=1, reference_text=" Invoice  INV-1 ")
    equivalent = _transaction(
        row_number=99,
        reference_text="invoice\tinv-1",
    )

    assert make_idempotency_key(first, "INV-2025-0001") == make_idempotency_key(
        equivalent, "INV-2025-0001"
    )


@pytest.mark.parametrize(
    "changed",
    [
        {"amount": "101.00"},
        {"booking_date": date(2025, 1, 3)},
        {"payer_name": "Other GmbH"},
    ],
)
def test_idempotency_key_changes_with_transaction_fields(changed) -> None:
    first = _transaction()
    different = _transaction(**changed)

    assert make_idempotency_key(first, "INV-2025-0001") != make_idempotency_key(
        different, "INV-2025-0001"
    )


def test_idempotency_key_changes_for_invoice() -> None:
    transaction = _transaction()

    assert make_idempotency_key(
        transaction, "INV-2025-0001"
    ) != make_idempotency_key(transaction, "INV-2025-0002")


def test_409_is_rejected_once_with_server_message() -> None:
    server_message = "Idempotency key was already used with a different request."
    client, requests = _client(
        lambda _: _payment_response(409, detail=server_message)
    )

    with pytest.raises(ERPRejectedError) as error:
        client.book_payment(
            "INV-2025-0001", Decimal("12.50"), "reference", "key-409"
        )

    assert error.value.status_code == 409
    assert server_message in str(error.value)
    assert len(requests) == 1
