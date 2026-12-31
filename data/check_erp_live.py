import os
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv

from reconciler.erp_client import (
    BookingResult,
    ERPAuthError,
    ERPClient,
)


_WRONG_TOKEN = "deliberately-wrong-live-check-token"


def _safe_error_message(error: Exception, *secrets: str) -> str:
    message = str(error)
    for secret in secrets:
        if secret:
            message = message.replace(secret, "[redacted]")
    return message


def _print_error(label: str, error: Exception, *secrets: str) -> None:
    status_code = getattr(error, "status_code", None)
    status = f" status_code={status_code}" if status_code is not None else ""
    message = _safe_error_message(error, *secrets)
    print(f"{label}: {type(error).__name__}{status}: {message}")


def _print_result(label: str, result: BookingResult) -> None:
    print(
        f"{label}: status_code={result.status_code}, "
        f"created={result.created}, payment_id={result.payment_id}"
    )


def main() -> None:
    project_root = Path(__file__).resolve().parents[1]
    load_dotenv(project_root / "bank_erp" / ".env")

    token = os.getenv("ERP_TOKEN", "")
    client = None
    try:
        client = ERPClient.from_env()
    except Exception as exc:
        _print_error("ERP client setup", exc, token, _WRONG_TOKEN)

    unpaid_invoices = []
    if client is None:
        print("Step 1: skipped because the ERP client could not be created.")
    else:
        try:
            unpaid_invoices = client.fetch_unpaid_invoices()
            print(f"Step 1: unpaid invoice count={len(unpaid_invoices)}")
            if unpaid_invoices:
                print(f"First unpaid invoice: {unpaid_invoices[0]}")
            else:
                print("First unpaid invoice: none")
        except Exception as exc:
            _print_error("Step 1 failed", exc, token, _WRONG_TOKEN)

    last_invoice = unpaid_invoices[-1] if unpaid_invoices else None
    if client is None or last_invoice is None:
        for step in (2, 3, 4, 5):
            print(f"Step {step}: skipped because there is no usable unpaid invoice.")
    else:
        reference = "Live ERP idempotency check"
        try:
            first_result = client.book_payment(
                last_invoice.invoice_number,
                Decimal("1.00"),
                reference,
                "live-check-001",
            )
            _print_result("Step 2", first_result)
        except Exception as exc:
            _print_error("Step 2 failed", exc, token, _WRONG_TOKEN)

        try:
            replay_result = client.book_payment(
                last_invoice.invoice_number,
                Decimal("1.00"),
                reference,
                "live-check-001",
            )
            _print_result("Step 3", replay_result)
        except Exception as exc:
            _print_error("Step 3 failed", exc, token, _WRONG_TOKEN)

        try:
            different_amount_result = client.book_payment(
                last_invoice.invoice_number,
                Decimal("2.00"),
                reference,
                "live-check-001",
            )
            _print_result(
                "Step 4 (same key, different amount)",
                different_amount_result,
            )
        except Exception as exc:
            _print_error(
                "Step 4 (same key, different amount)",
                exc,
                token,
                _WRONG_TOKEN,
            )

        try:
            excessive_amount = last_invoice.balance + Decimal("1000000.00")
            client.book_payment(
                last_invoice.invoice_number,
                excessive_amount,
                reference,
                "live-check-overbalance-001",
            )
            print(
                "Step 5: unexpectedly accepted the over-balance payment "
                f"(amount={excessive_amount})."
            )
        except Exception as exc:
            _print_error("Step 5", exc, token, _WRONG_TOKEN)

    wrong_token_client = None
    try:
        erp_url = os.getenv("ERP_URL")
        if not erp_url:
            raise RuntimeError("ERP_URL is missing from the environment.")
        wrong_token_client = ERPClient(erp_url, _WRONG_TOKEN)
        wrong_token_client.fetch_unpaid_invoices()
        print(
            "Step 6: unexpectedly authenticated with the deliberately wrong token."
        )
    except ERPAuthError as exc:
        print(f"Step 6: {type(exc).__name__}: {exc}")
    except Exception as exc:
        _print_error("Step 6 failed", exc, token, _WRONG_TOKEN)
    finally:
        if wrong_token_client is not None:
            wrong_token_client.close()
        if client is not None:
            client.close()


if __name__ == "__main__":
    main()
