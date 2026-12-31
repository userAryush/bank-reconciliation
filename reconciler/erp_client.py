import hashlib
import json
import os
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from urllib.parse import urljoin

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from reconciler.invoices import Invoice
from reconciler.models import Transaction


class ERPError(Exception):
    """Base exception for ERP client failures."""


class ERPAuthError(ERPError):
    """Raised when the ERP rejects the authentication credentials."""

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        super().__init__(f"ERP authentication failed with status {status_code}.")


class ERPRejectedError(ERPError):
    """Raised when the ERP rejects a request."""

    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        self.message = message
        super().__init__(f"ERP rejected the request ({status_code}): {message}")


class ERPUnavailableError(ERPError):
    """Raised when the ERP remains unavailable after retries."""


class _RetryableResponse(Exception):
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


@dataclass
class BookingResult:
    created: bool
    payment_id: int | None
    status_code: int
    invoice_number: str
    amount: Decimal


def make_idempotency_key(tx: Transaction, invoice_number: str) -> str:
    normalized_reference = " ".join(tx.reference_text.split()).lower()
    components = (
        tx.booking_date.isoformat(),
        tx.payer_name,
        normalized_reference,
        format(tx.amount, ".2f"),
        invoice_number,
    )
    digest = hashlib.sha256("\x1f".join(components).encode("utf-8")).hexdigest()
    return f"recon-{digest}"


class ERPClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = 10.0,
        max_attempts: int = 4,
        wait_min: float = 0.5,
        wait_max: float = 8.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not base_url.strip():
            raise ValueError("ERP base_url must not be empty.")
        if not token.strip():
            raise ValueError("ERP token must not be empty.")
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1.")

        self._token = token
        self._client = httpx.Client(
            base_url=base_url.rstrip("/") + "/",
            headers={"Authorization": f"Token {token}"},
            timeout=timeout,
            transport=transport,
        )
        self._max_attempts = max_attempts
        self._wait_min = wait_min
        self._wait_max = wait_max

    @classmethod
    def from_env(cls, **kwargs: Any) -> "ERPClient":
        base_url = os.getenv("ERP_URL")
        token = os.getenv("ERP_TOKEN")
        missing = [
            name
            for name, value in (("ERP_URL", base_url), ("ERP_TOKEN", token))
            if not value or not value.strip()
        ]
        if missing:
            raise ERPError(
                f"Missing required environment variable(s): {', '.join(missing)}."
            )
        return cls(base_url, token, **kwargs)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "ERPClient":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _safe_message(self, message: object) -> str:
        text = str(message)
        if self._token:
            text = text.replace(self._token, "[redacted]")
        return text

    @staticmethod
    def _server_message(response: httpx.Response) -> str:
        try:
            payload = response.json()
        except ValueError:
            text = response.text.strip()
            return text or response.reason_phrase

        if isinstance(payload, dict) and "detail" in payload:
            return str(payload["detail"])
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)

    def _raise_for_error(self, response: httpx.Response) -> None:
        status_code = response.status_code
        if status_code in (401, 403):
            raise ERPAuthError(status_code)
        if 400 <= status_code < 500:
            raise ERPRejectedError(
                status_code,
                self._safe_message(self._server_message(response)),
            )
        if status_code >= 500:
            raise ERPUnavailableError(
                f"ERP returned server error {status_code}."
            )

    def _pagination_url(
        self, response: httpx.Response, next_value: str
    ) -> str:
        candidate = httpx.URL(urljoin(str(response.url), next_value))
        base_url = self._client.base_url
        if (
            (candidate.scheme, candidate.host, candidate.port)
            != (base_url.scheme, base_url.host, base_url.port)
            or candidate.username
            or candidate.password
        ):
            raise ERPError(
                "ERP pagination returned a URL outside the configured service."
            )
        return str(candidate)

    def fetch_unpaid_invoices(self) -> list[Invoice]:
        invoices: list[Invoice] = []
        next_url: str | None = "/api/invoices/?status=unpaid"

        while next_url:
            response = self._client.get(next_url)
            self._raise_for_error(response)
            try:
                payload = response.json()
            except ValueError:
                raise ERPError("ERP returned invalid invoice JSON.") from None

            if isinstance(payload, list):
                rows = payload
                next_url = None
            elif isinstance(payload, dict) and isinstance(payload.get("results"), list):
                rows = payload["results"]
                next_value = payload.get("next")
                next_url = (
                    self._pagination_url(response, next_value)
                    if next_value
                    else None
                )
            else:
                raise ERPError("ERP returned an unsupported invoice response.")

            for row in rows:
                try:
                    invoices.append(
                        Invoice(
                            invoice_number=row["invoice_number"],
                            customer_id=None,
                            customer_name=row["customer_name"],
                            amount=Decimal(str(row["amount"])),
                            balance=Decimal(str(row["balance"])),
                            due_date=row["due_date"],
                        )
                    )
                except (KeyError, ValueError, TypeError) as exc:
                    raise ERPError(
                        "ERP returned an invalid invoice record."
                    ) from None

        return invoices

    def book_payment(
        self,
        invoice_number: str,
        amount: Decimal,
        reference: str,
        idempotency_key: str,
    ) -> BookingResult:
        body = {
            "invoice_number": invoice_number,
            "amount": format(amount, ".2f"),
            "reference": reference,
            "idempotency_key": idempotency_key,
        }

        @retry(
            retry=retry_if_exception_type(
                (httpx.TransportError, _RetryableResponse)
            ),
            stop=stop_after_attempt(self._max_attempts),
            wait=wait_exponential(
                multiplier=1,
                min=self._wait_min,
                max=self._wait_max,
            ),
            reraise=True,
        )
        def send_payment() -> httpx.Response:
            response = self._client.post("/api/payments/", json=body)
            if response.status_code == 429 or response.status_code >= 500:
                raise _RetryableResponse(response.status_code)
            if response.status_code in (401, 403) or 400 <= response.status_code < 500:
                self._raise_for_error(response)
            return response

        try:
            response = send_payment()
        except (httpx.TransportError, _RetryableResponse) as exc:
            status_note = (
                f" (last status {exc.status_code})"
                if isinstance(exc, _RetryableResponse)
                else ""
            )
            raise ERPUnavailableError(
                f"ERP request failed after {self._max_attempts} attempts{status_note}."
            ) from None

        if response.status_code not in (200, 201):
            self._raise_for_error(response)
            raise ERPError(
                f"ERP returned unexpected status {response.status_code}."
            )

        try:
            payload = response.json()
            payment_id = payload.get("id")
            payment_id = int(payment_id) if payment_id is not None else None
        except (ValueError, TypeError, AttributeError):
            payment_id = None

        return BookingResult(
            created=response.status_code == 201,
            payment_id=payment_id,
            status_code=response.status_code,
            invoice_number=invoice_number,
            amount=amount,
        )
