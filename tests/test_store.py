import json
import sqlite3
from datetime import date
from decimal import Decimal

import pytest

from reconciler.store import Store


def _running_store(tmp_path):
    store = Store(tmp_path / "store.db")
    run_id = store.start_run(
        "statement.csv",
        "a" * 64,
        "rules",
        False,
    )
    return store, run_id


def test_audit_log_rejects_update_and_delete(tmp_path) -> None:
    store, run_id = _running_store(tmp_path)
    audit_id = store.log(run_id, 1, "parsed", {"amount": "12.30"})

    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        store.connection.execute(
            "UPDATE audit_log SET event = 'changed' WHERE id = ?",
            (audit_id,),
        )
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        store.connection.execute(
            "DELETE FROM audit_log WHERE id = ?",
            (audit_id,),
        )

    assert store.audit_for_run(run_id)[0]["event"] == "parsed"
    store.close()


def test_exceptions_can_be_listed_and_resolved(tmp_path) -> None:
    store, run_id = _running_store(tmp_path)
    exception_id = store.open_exception(
        run_id,
        4,
        "review",
        "Needs manual review",
        {
            "amount": Decimal("12.34"),
            "date": date(2025, 1, 2),
        },
    )

    opened = store.list_exceptions(status="open")
    assert len(opened) == 1
    assert opened[0]["id"] == exception_id
    assert json.loads(opened[0]["payload_json"]) == {
        "amount": "12.34",
        "date": "2025-01-02",
    }

    assert store.resolve_exception(exception_id, "Reviewed manually")
    assert store.list_exceptions(status="open") == []
    resolved = store.list_exceptions(status="resolved")
    assert resolved[0]["resolution_note"] == "Reviewed manually"
    assert resolved[0]["resolved_at"]
    store.close()


def test_default_path_uses_environment_and_creates_parent(monkeypatch, tmp_path) -> None:
    db_path = tmp_path / "var" / "runs.db"
    monkeypatch.setenv("RECONCILER_DB", str(db_path))

    store = Store()

    assert db_path.is_file()
    store.close()


def test_open_exceptions_are_deduplicated_within_and_across_runs(tmp_path) -> None:
    store, first_run = _running_store(tmp_path)
    payload = {
        "booking_date": "2025-01-02",
        "payer_name": "Example GmbH",
        "reference_text": " Invoice   INV-2025-0001 ",
        "amount": "100.0",
    }

    exception_id = store.open_exception(
        first_run, 1, "review", "Needs review", payload
    )
    same_run_id = store.open_exception(
        first_run,
        2,
        "review",
        "Same item, different text spacing",
        {
            **payload,
            "reference_text": "invoice INV-2025-0001",
            "amount": "100.00",
        },
    )
    second_run = store.start_run(
        "statement-2.csv",
        "b" * 64,
        "rules",
        False,
    )
    cross_run_id = store.open_exception(
        second_run, 1, "review", "Same item in another run", payload
    )

    assert same_run_id == cross_run_id == exception_id
    assert len(store.list_exceptions(status="open")) == 1
    duplicate_events = [
        event
        for event in store.audit_for_run(first_run) + store.audit_for_run(second_run)
        if event["event"] == "exception_already_open"
    ]
    assert len(duplicate_events) == 2
    assert all(
        json.loads(event["payload_json"])["exception_id"] == exception_id
        for event in duplicate_events
    )
    store.close()


def test_resolved_exception_can_be_opened_again_in_later_run(tmp_path) -> None:
    store, first_run = _running_store(tmp_path)
    payload = {
        "booking_date": "2025-02-03",
        "payer_name": "Another GmbH",
        "reference_text": "INV-2025-0002",
        "amount": "12.34",
    }
    original_id = store.open_exception(
        first_run, 1, "review", "Needs review", payload
    )
    assert store.resolve_exception(original_id, "Reviewed")
    second_run = store.start_run(
        "statement-2.csv",
        "c" * 64,
        "rules",
        False,
    )

    reopened_id = store.open_exception(
        second_run, 1, "review", "Needs review again", payload
    )

    assert reopened_id != original_id
    assert len(store.list_exceptions(status="open")) == 1
    assert len(store.list_exceptions(status="resolved")) == 1
    store.close()
