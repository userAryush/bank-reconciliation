import hashlib
import json
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from reconciler.booking import BookingOutcome, book_decision
from reconciler.decision import Decision, decide_all
from reconciler.erp_client import (
    ERPAuthError,
    ERPUnavailableError,
    make_idempotency_key,
)
from reconciler.matching.matcher import MatchResult, match_all
from reconciler.models import Transaction
from reconciler.parsers.statement import parse_statement
from reconciler.store import Store


class AlreadyProcessedError(Exception):
    def __init__(self, run_id: int) -> None:
        self.run_id = run_id
        super().__init__(f"Statement was already processed by run {run_id}.")


@dataclass
class RunSummary:
    run_id: int
    transactions: int
    auto_booked: int
    would_book: int
    review: int
    duplicates_rejected: int
    parse_rejects: int
    booking_failures: int
    total_amount_booked: str
    status: str
    dry_run: bool


def _transaction_payload(transaction: Transaction) -> dict[str, Any]:
    return {
        "booking_date": transaction.booking_date.isoformat(),
        "payer_name": transaction.payer_name,
        "reference_text": transaction.reference_text,
        "amount": str(transaction.amount),
    }


def _summary_dict(summary: RunSummary) -> dict[str, Any]:
    return asdict(summary)


def _summary_line_counts(
    summary: RunSummary,
) -> tuple[int, int, int, int]:
    errors = summary.parse_rejects + summary.booking_failures
    return (
        summary.auto_booked,
        summary.review,
        summary.duplicates_rejected,
        errors,
    )


def format_summary(summary: RunSummary) -> str:
    auto_booked, review, duplicates, errors = _summary_line_counts(summary)
    if summary.dry_run:
        line = (
            f"{summary.transactions} transactions: {summary.would_book} "
            f"would be booked, {review} to review, "
            f"{duplicates} duplicates rejected, {errors} errors"
        )
    else:
        line = (
            f"{summary.transactions} transactions: {auto_booked} auto-booked, "
            f"{review} to review, {duplicates} duplicates rejected, "
            f"{errors} errors"
        )
    return f"{line} (dry run)" if summary.dry_run else line


def _record_exception(
    store: Store,
    run_id: int,
    row_number: int | None,
    kind: str,
    reason: str,
    payload: dict[str, Any],
    *,
    dry_run: bool,
) -> int | None:
    if dry_run:
        store.log(
            run_id,
            row_number,
            "would_open_exception",
            {
                "kind": kind,
                "reason": reason,
                "payload": payload,
            },
        )
        return None
    return store.open_exception(run_id, row_number, kind, reason, payload)


def _build_summary(
    *,
    run_id: int,
    transactions: int,
    decisions: list[Decision],
    parse_rejects: int,
    booking_failures: int,
    booked_total: Decimal,
    status: str,
    dry_run: bool,
    auto_booked: int,
    would_book: int,
) -> RunSummary:
    return RunSummary(
        run_id=run_id,
        transactions=transactions,
        auto_booked=auto_booked,
        would_book=would_book,
        review=sum(decision.action == "review" for decision in decisions),
        duplicates_rejected=sum(
            decision.action == "reject_duplicate" for decision in decisions
        ),
        parse_rejects=parse_rejects,
        booking_failures=booking_failures,
        total_amount_booked=str(booked_total),
        status=status,
        dry_run=dry_run,
    )


def _booking_payload(outcome: BookingOutcome) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    successes = [
        {
            "invoice_number": result.invoice_number,
            "amount": str(result.amount),
            "created": result.created,
            "payment_id": result.payment_id,
            "status_code": result.status_code,
        }
        for result in outcome.results
    ]
    failures = [
        {
            "invoice_number": error.invoice_number,
            "error_type": error.error_type,
            "message": error.message,
        }
        for error in outcome.errors
    ]
    return successes, failures


def _finalize_abort(
    store: Store,
    summary: RunSummary,
    reason: str,
) -> None:
    store.log(
        summary.run_id,
        None,
        "run_aborted",
        {"reason": reason},
    )
    store.finish_run(summary.run_id, _summary_dict(summary), status="aborted")


def run_pipeline(
    statement_path: str | Path,
    erp_client: Any,
    store: Store,
    *,
    llm_client: Any = None,
    dry_run: bool = False,
    allow_reprocess: bool = False,
    max_consecutive_unavailable: int = 3,
) -> RunSummary:
    path = Path(statement_path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    existing_run = store.find_run_by_hash(digest)
    if existing_run is not None and not allow_reprocess:
        raise AlreadyProcessedError(int(existing_run["id"]))

    run_id = store.start_run(
        path.resolve(),
        digest,
        method="pending",
        dry_run=dry_run,
    )
    store.log(
        run_id,
        None,
        "run_started",
        {
            "statement_path": str(path.resolve()),
            "statement_sha256": digest,
            "dry_run": dry_run,
        },
    )

    decisions: list[Decision] = []
    parse_reject_count = 0
    booking_failures = 0
    auto_booked = 0
    would_book = 0
    booked_total = Decimal("0")
    transactions: list[Transaction] = []
    summary = _build_summary(
        run_id=run_id,
        transactions=0,
        decisions=decisions,
        parse_rejects=0,
        booking_failures=0,
        booked_total=booked_total,
        status="aborted",
        dry_run=dry_run,
        auto_booked=0,
        would_book=0,
    )

    try:
        parse_result = parse_statement(path, llm_client)
        transactions = parse_result.transactions
        parse_reject_count = len(parse_result.rejects)
        store.set_run_method(run_id, parse_result.method)
        store.log(
            run_id,
            None,
            "parsed",
            {
                "transactions": len(transactions),
                "rejects": parse_reject_count,
                "method": parse_result.method,
                "warnings": parse_result.warnings,
            },
        )
        for reject in parse_result.rejects:
            row_number = reject.get("row_number")
            store.log(run_id, row_number, "parse_rejected", reject)
            _record_exception(
                store,
                run_id,
                row_number,
                "parse_reject",
                str(reject.get("error", "Statement row could not be parsed.")),
                reject,
                dry_run=dry_run,
            )

        invoices = erp_client.fetch_unpaid_invoices()
        store.log(
            run_id,
            None,
            "invoices_fetched",
            {"count": len(invoices)},
        )
        match_results = match_all(transactions, invoices)
        match_by_row: dict[int, MatchResult] = {
            match.row_number: match for match in match_results
        }
        decisions = decide_all(
            transactions,
            match_results,
            invoices,
            method=parse_result.method,
        )

        transactions_by_row = {
            transaction.row_number: transaction for transaction in transactions
        }
        consecutive_unavailable = 0
        status = "completed"
        for decision_index, decision in enumerate(decisions):
            transaction = transactions_by_row[decision.row_number]
            match = match_by_row.get(decision.row_number)
            amount_details = {
                invoice_number: str(amount)
                for invoice_number, amount in decision.amounts_applied.items()
            }
            store.log(
                run_id,
                decision.row_number,
                "decided",
                {
                    "action": decision.action,
                    "invoice_numbers": decision.invoice_numbers,
                    "amounts": amount_details,
                    "confidence": match.confidence if match else 0.0,
                    "amount_status": match.amount_status if match else "unknown",
                    "reason": decision.reason,
                },
            )

            if decision.action == "reject_duplicate":
                continue
            if decision.action == "review":
                _record_exception(
                    store,
                    run_id,
                    decision.row_number,
                    "review",
                    decision.reason,
                    _transaction_payload(transaction),
                    dry_run=dry_run,
                )
                continue
            if dry_run:
                would_book += 1
                store.log(
                    run_id,
                    decision.row_number,
                    "would_book",
                    {
                        "invoice_numbers": decision.invoice_numbers,
                        "amounts": amount_details,
                    },
                )
                continue

            idempotency_keys = {
                invoice_number: make_idempotency_key(transaction, invoice_number)
                for invoice_number in decision.amounts_applied
            }
            store.log(
                run_id,
                decision.row_number,
                "booking_attempted",
                {
                    "idempotency_keys": idempotency_keys,
                    "amounts": amount_details,
                },
            )
            try:
                outcome = book_decision(erp_client, transaction, decision)
            except ERPAuthError as exc:
                booking_failures += 1
                summary = _build_summary(
                    run_id=run_id,
                    transactions=len(transactions),
                    decisions=decisions,
                    parse_rejects=parse_reject_count,
                    booking_failures=booking_failures,
                    booked_total=booked_total,
                    status="aborted",
                    dry_run=dry_run,
                    auto_booked=auto_booked,
                    would_book=would_book,
                )
                store.log(
                    run_id,
                    decision.row_number,
                    "booking_failed",
                    {"reason": str(exc), "error_type": type(exc).__name__},
                )
                _record_exception(
                    store,
                    run_id,
                    decision.row_number,
                    "booking_failed",
                    str(exc),
                    {
                        "transaction": _transaction_payload(transaction),
                        "invoice_numbers": list(decision.amounts_applied),
                        "succeeded": [],
                        "failed": [
                            {
                                "invoice_number": invoice_number,
                                "reason": str(exc),
                            }
                            for invoice_number in decision.amounts_applied
                        ],
                    },
                    dry_run=dry_run,
                )
                _finalize_abort(store, summary, str(exc))
                raise

            successes, failures = _booking_payload(outcome)
            for result in outcome.results:
                event = "booked" if result.created else "replayed"
                store.log(
                    run_id,
                    decision.row_number,
                    event,
                    {
                        "invoice_number": result.invoice_number,
                        "amount": str(result.amount),
                        "payment_id": result.payment_id,
                        "status_code": result.status_code,
                    },
                )
                booked_total += result.amount

            if outcome.status in {"booked", "already_booked"}:
                auto_booked += 1
                consecutive_unavailable = 0
            else:
                booking_failures += 1
                unavailable_only = bool(outcome.errors) and all(
                    error.error_type == ERPUnavailableError.__name__
                    for error in outcome.errors
                ) and not outcome.results
                consecutive_unavailable = (
                    consecutive_unavailable + 1 if unavailable_only else 0
                )
                event = (
                    "booking_partial"
                    if outcome.status == "partially_booked"
                    else "booking_failed"
                )
                exception_kind = (
                    "booking_partial"
                    if outcome.status == "partially_booked"
                    else "booking_failed"
                )
                failure_reasons = "; ".join(
                    f"{error['invoice_number']}: {error['message']}"
                    for error in failures
                )
                reason = (
                    f"Booking {outcome.status}: {failure_reasons}"
                    if failure_reasons
                    else f"Booking {outcome.status}."
                )
                store.log(
                    run_id,
                    decision.row_number,
                    event,
                    {
                        "succeeded": successes,
                        "failed": failures,
                        "reason": reason,
                    },
                )
                _record_exception(
                    store,
                    run_id,
                    decision.row_number,
                    exception_kind,
                    reason,
                    {
                        "transaction": _transaction_payload(transaction),
                        "succeeded": successes,
                        "failed": failures,
                    },
                    dry_run=dry_run,
                )

                if (
                    max_consecutive_unavailable > 0
                    and consecutive_unavailable >= max_consecutive_unavailable
                ):
                    status = "aborted"
                    for remaining in decisions[decision_index + 1 :]:
                        if remaining.action != "auto_book":
                            continue
                        store.log(
                            run_id,
                            remaining.row_number,
                            "not_attempted",
                            {
                                "invoice_numbers": remaining.invoice_numbers,
                                "reason": "ERP unavailable threshold reached.",
                            },
                        )
                        remaining_transaction = transactions_by_row[
                            remaining.row_number
                        ]
                        _record_exception(
                            store,
                            run_id,
                            remaining.row_number,
                            "not_attempted",
                            "ERP unavailable threshold reached; booking was not attempted.",
                            {
                                "transaction": _transaction_payload(
                                    remaining_transaction
                                ),
                                "invoice_numbers": remaining.invoice_numbers,
                                "amounts": {
                                    number: str(amount)
                                    for number, amount
                                    in remaining.amounts_applied.items()
                                },
                            },
                            dry_run=dry_run,
                        )
                    break

        summary = _build_summary(
            run_id=run_id,
            transactions=len(transactions),
            decisions=decisions,
            parse_rejects=parse_reject_count,
            booking_failures=booking_failures,
            booked_total=booked_total,
            status=status,
            dry_run=dry_run,
            auto_booked=auto_booked,
            would_book=would_book,
        )
        store.finish_run(
            run_id,
            _summary_dict(summary),
            status=status,
        )
        return summary
    except ERPAuthError as exc:
        run = store.get_run(run_id)
        if run is not None and run["status"] == "running":
            summary = _build_summary(
                run_id=run_id,
                transactions=len(transactions),
                decisions=decisions,
                parse_rejects=parse_reject_count,
                booking_failures=booking_failures,
                booked_total=booked_total,
                status="aborted",
                dry_run=dry_run,
                auto_booked=auto_booked,
                would_book=would_book,
            )
            _finalize_abort(store, summary, str(exc))
        raise
    except Exception as exc:
        if summary.status != "aborted" or summary.transactions == 0:
            summary = _build_summary(
                run_id=run_id,
                transactions=len(transactions),
                decisions=decisions,
                parse_rejects=parse_reject_count,
                booking_failures=booking_failures,
                booked_total=booked_total,
                status="aborted",
                dry_run=dry_run,
                auto_booked=auto_booked,
                would_book=would_book,
            )
        _finalize_abort(store, summary, str(exc))
        raise


def summary_from_json(summary_json: str) -> RunSummary:
    """Reconstruct a stored run summary."""
    data = json.loads(summary_json)
    return RunSummary(**data)
