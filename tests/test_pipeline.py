import json
from decimal import Decimal
from pathlib import Path

import pytest

from reconciler.erp_client import (
    BookingResult,
    ERPAuthError,
    ERPRejectedError,
    ERPUnavailableError,
)
from reconciler.invoices import Invoice, load_invoices_csv
from reconciler.pipeline import (
    AlreadyProcessedError,
    format_summary,
    run_pipeline,
)
from reconciler.store import Store


PROJECT_ROOT = Path(__file__).resolve().parents[1]
STATEMENT = PROJECT_ROOT / "data" / "output" / "bank_statement.csv"
INVOICE_CSV = PROJECT_ROOT / "data" / "output" / "open_invoices.csv"
FAKE_TOKEN = "never-store-this-token"


class FakeERP:
    def __init__(self) -> None:
        self.invoices = {
            invoice.invoice_number: invoice.model_copy(deep=True)
            for invoice in load_invoices_csv(INVOICE_CSV)
        }
        self.payments: list[BookingResult] = []
        self.keys: dict[str, tuple[str, Decimal]] = {}
        self.calls: list[tuple[str, Decimal, str]] = []
        self.references: list[str] = []
        self.fetch_count = 0

    def fetch_unpaid_invoices(self) -> list[Invoice]:
        self.fetch_count += 1
        return [
            invoice.model_copy(deep=True)
            for invoice in self.invoices.values()
            if invoice.balance > 0
        ]

    def book_payment(
        self,
        invoice_number: str,
        amount: Decimal,
        reference: str,
        idempotency_key: str,
    ) -> BookingResult:
        self.calls.append((invoice_number, amount, idempotency_key))
        self.references.append(reference)
        existing = self.keys.get(idempotency_key)
        if existing is not None:
            if existing != (invoice_number, amount):
                raise ERPRejectedError(409, "Idempotency conflict.")
            payment = next(
                payment
                for payment in self.payments
                if payment.invoice_number == invoice_number
                and payment.amount == amount
            )
            return BookingResult(
                False,
                payment.payment_id,
                200,
                invoice_number,
                amount,
            )

        invoice = self.invoices[invoice_number]
        if amount > invoice.balance:
            raise ERPRejectedError(400, "Overpayment.")
        invoice.balance -= amount
        self.keys[idempotency_key] = (invoice_number, amount)
        result = BookingResult(
            True,
            len(self.payments) + 1,
            201,
            invoice_number,
            amount,
        )
        self.payments.append(result)
        return result


class PartialFailureERP(FakeERP):
    def __init__(self) -> None:
        super().__init__()
        self.failed_once = False

    def book_payment(
        self,
        invoice_number: str,
        amount: Decimal,
        reference: str,
        idempotency_key: str,
    ) -> BookingResult:
        if invoice_number == "INV-2025-0081" and not self.failed_once:
            self.failed_once = True
            self.calls.append((invoice_number, amount, idempotency_key))
            self.references.append(reference)
            raise ERPRejectedError(400, "Synthetic second invoice failure.")
        return super().book_payment(
            invoice_number,
            amount,
            reference,
            idempotency_key,
        )


class UnavailableERP(FakeERP):
    def __init__(self, fail_count: int = 3) -> None:
        super().__init__()
        self.fail_count = fail_count

    def book_payment(
        self,
        invoice_number: str,
        amount: Decimal,
        reference: str,
        idempotency_key: str,
    ) -> BookingResult:
        if self.fail_count:
            self.fail_count -= 1
            self.calls.append((invoice_number, amount, idempotency_key))
            self.references.append(reference)
            raise ERPUnavailableError("ERP temporarily unavailable.")
        return super().book_payment(
            invoice_number,
            amount,
            reference,
            idempotency_key,
        )


class AuthFailureERP(FakeERP):
    def book_payment(
        self,
        invoice_number: str,
        amount: Decimal,
        reference: str,
        idempotency_key: str,
    ) -> BookingResult:
        self.calls.append((invoice_number, amount, idempotency_key))
        self.references.append(reference)
        raise ERPAuthError(401)


@pytest.fixture
def store(tmp_path):
    instance = Store(tmp_path / "reconciler.db")
    yield instance
    instance.close()


def test_full_pipeline_on_real_statement(store) -> None:
    erp = FakeERP()

    summary = run_pipeline(STATEMENT, erp, store)

    assert summary.transactions == 120
    assert summary.auto_booked == 102
    assert summary.review == 15
    assert summary.duplicates_rejected == 3
    assert summary.booking_failures == 0
    assert summary.total_amount_booked
    assert len(erp.payments) == 109
    assert len(erp.calls) == 109
    assert all(invoice.balance >= 0 for invoice in erp.invoices.values())
    exceptions = store.list_exceptions(status="open", run_id=summary.run_id)
    assert len(exceptions) == 15
    assert all(exception["kind"] == "review" for exception in exceptions)


def test_dry_run_never_books_and_logs_would_book(store) -> None:
    erp = FakeERP()

    summary = run_pipeline(STATEMENT, erp, store, dry_run=True)

    assert summary.auto_booked == 0
    assert summary.would_book == 102
    assert erp.calls == []
    assert sum(
        event["event"] == "would_book"
        for event in store.audit_for_run(summary.run_id)
    ) == 102


def test_duplicate_run_is_rejected_before_touching_erp(store) -> None:
    erp = FakeERP()
    first = run_pipeline(STATEMENT, erp, store)
    fetches_before = erp.fetch_count
    calls_before = len(erp.calls)

    with pytest.raises(AlreadyProcessedError, match=str(first.run_id)):
        run_pipeline(STATEMENT, erp, store)

    assert erp.fetch_count == fetches_before
    assert len(erp.calls) == calls_before


def test_allow_reprocess_does_not_create_new_payments(store) -> None:
    erp = FakeERP()
    first = run_pipeline(STATEMENT, erp, store)
    original_payment_count = len(erp.payments)

    second = run_pipeline(
        STATEMENT,
        erp,
        store,
        allow_reprocess=True,
    )

    assert first.auto_booked == 102
    assert len(erp.payments) == original_payment_count == 109
    assert second.run_id != first.run_id


def test_multi_invoice_partial_booking_exception_names_both_invoices(store) -> None:
    erp = PartialFailureERP()

    summary = run_pipeline(STATEMENT, erp, store)

    partial = [
        item
        for item in store.list_exceptions(run_id=summary.run_id)
        if item["kind"] == "booking_partial"
    ]
    assert len(partial) == 1
    payload = json.loads(partial[0]["payload_json"])
    mentioned = {
        result["invoice_number"] for result in payload["succeeded"]
    } | {result["invoice_number"] for result in payload["failed"]}
    assert mentioned == {"INV-2025-0085", "INV-2025-0081"}


def test_consecutive_unavailable_aborts_and_marks_remaining_auto_books(store) -> None:
    erp = UnavailableERP()

    summary = run_pipeline(
        STATEMENT,
        erp,
        store,
        max_consecutive_unavailable=3,
    )

    assert summary.status == "aborted"
    assert len(erp.calls) == 3
    not_attempted = [
        exception
        for exception in store.list_exceptions(run_id=summary.run_id)
        if exception["kind"] == "not_attempted"
    ]
    assert len(not_attempted) > 0
    assert store.get_run(summary.run_id)["status"] == "aborted"


def test_auth_error_aborts_run_and_reraises(store) -> None:
    erp = AuthFailureERP()

    with pytest.raises(ERPAuthError):
        run_pipeline(STATEMENT, erp, store)

    run = store.connection.execute(
        "SELECT id, status FROM runs ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert run["status"] == "aborted"
    assert erp.calls


def test_decision_reasons_and_audit_money_serialization(store) -> None:
    erp = FakeERP()

    summary = run_pipeline(STATEMENT, erp, store)

    entries = store.audit_for_run(summary.run_id)
    decisions = [
        json.loads(entry["payload_json"])
        for entry in entries
        if entry["event"] == "decided"
    ]
    assert all(decision["reason"].strip() for decision in decisions)

    def check_payload(value, key: str | None = None) -> None:
        if isinstance(value, dict):
            for child_key, child in value.items():
                if child_key == "amount":
                    assert isinstance(child, str)
                elif child_key in {"amounts", "amounts_applied"}:
                    assert isinstance(child, dict)
                    assert all(
                        isinstance(amount, str)
                        for amount in child.values()
                    )
                check_payload(child, child_key)
        elif isinstance(value, list):
            for child in value:
                check_payload(child, key)
        elif key in {"amount", "total_amount", "total_amount_booked"}:
            if value is not None:
                assert isinstance(value, str)
        assert not (
            isinstance(value, float)
            and key in {"amount", "amounts", "amounts_applied"}
        )

    for entry in entries:
        serialized = entry["payload_json"]
        assert FAKE_TOKEN not in serialized
        check_payload(json.loads(serialized))


def test_format_summary_is_exact() -> None:
    from reconciler.pipeline import RunSummary

    summary = RunSummary(
        run_id=5,
        transactions=120,
        auto_booked=102,
        would_book=0,
        review=15,
        duplicates_rejected=3,
        parse_rejects=0,
        booking_failures=0,
        total_amount_booked="1.00",
        status="completed",
        dry_run=False,
    )

    assert format_summary(summary) == (
        "120 transactions: 102 auto-booked, 15 to review, "
        "3 duplicates rejected, 0 errors"
    )


def test_dry_run_summary_suffix() -> None:
    from reconciler.pipeline import RunSummary

    summary = RunSummary(
        run_id=5,
        transactions=1,
        auto_booked=0,
        would_book=1,
        review=0,
        duplicates_rejected=0,
        parse_rejects=0,
        booking_failures=0,
        total_amount_booked="0",
        status="completed",
        dry_run=True,
    )

    assert format_summary(summary).endswith("(dry run)")


def test_dry_run_creates_no_exceptions_and_logs_would_open_exception(store) -> None:
    erp = FakeERP()

    summary = run_pipeline(STATEMENT, erp, store, dry_run=True)

    assert store.list_exceptions(run_id=summary.run_id) == []
    events = store.audit_for_run(summary.run_id)
    assert any(event["event"] == "would_open_exception" for event in events)


def test_real_run_after_dry_run_of_same_file_is_allowed(store) -> None:
    erp = FakeERP()
    dry_summary = run_pipeline(STATEMENT, erp, store, dry_run=True)

    live_summary = run_pipeline(STATEMENT, erp, store)

    assert live_summary.run_id != dry_summary.run_id
    assert live_summary.auto_booked == 102
    assert len(erp.payments) == 109


def test_dry_run_summary_uses_would_be_booked_text() -> None:
    from reconciler.pipeline import RunSummary

    summary = RunSummary(
        run_id=5,
        transactions=120,
        auto_booked=0,
        would_book=102,
        review=15,
        duplicates_rejected=3,
        parse_rejects=0,
        booking_failures=0,
        total_amount_booked="0",
        status="completed",
        dry_run=True,
    )

    assert format_summary(summary) == (
        "120 transactions: 102 would be booked, 15 to review, "
        "3 duplicates rejected, 0 errors (dry run)"
    )
