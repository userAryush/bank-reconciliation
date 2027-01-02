import json
import hashlib
import os
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_default(value: object) -> str:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if hasattr(value, "isoformat"):
        return value.isoformat()  # type: ignore[no-any-return]
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _exception_fingerprint(
    kind: str,
    payload: dict[str, Any],
) -> str:
    transaction = payload.get("transaction", payload)
    if not isinstance(transaction, dict):
        transaction = {}
    raw_row = transaction.get("raw_row")
    if not isinstance(raw_row, dict):
        raw_row = {}

    booking_date = transaction.get(
        "booking_date",
        transaction.get("Buchungstag", raw_row.get("Buchungstag", "")),
    )
    payer_name = transaction.get(
        "payer_name",
        transaction.get("Auftraggeber", raw_row.get("Auftraggeber", "")),
    )
    reference_text = transaction.get(
        "reference_text",
        transaction.get(
            "Verwendungszweck",
            raw_row.get("Verwendungszweck", ""),
        ),
    )
    amount = transaction.get(
        "amount",
        transaction.get("Betrag", raw_row.get("Betrag", "")),
    )
    normalized_reference = " ".join(str(reference_text).split()).lower()
    try:
        normalized_amount = format(Decimal(str(amount)), ".2f")
    except (InvalidOperation, TypeError, ValueError):
        normalized_amount = str(amount)

    components = (
        kind,
        str(booking_date),
        str(payer_name),
        normalized_reference,
        normalized_amount,
    )
    return hashlib.sha256("\x1f".join(components).encode("utf-8")).hexdigest()


class Store:
    def __init__(self, path: str | Path | None = None) -> None:
        if path is None:
            path = os.environ.get("RECONCILER_DB", "var/reconciler.db")
        self.path = Path(path)
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
            connect_path = str(self.path)
        else:
            connect_path = ":memory:"

        self.connection = sqlite3.connect(connect_path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self._create_schema()

    def _create_schema(self) -> None:
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                statement_path TEXT NOT NULL,
                statement_sha256 TEXT NOT NULL,
                method TEXT NOT NULL,
                dry_run INTEGER NOT NULL CHECK (dry_run IN (0, 1)),
                status TEXT NOT NULL CHECK (
                    status IN ('running', 'completed', 'aborted')
                ),
                summary_json TEXT
            );

            CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id INTEGER NOT NULL REFERENCES runs(id),
                ts TEXT NOT NULL,
                row_number INTEGER,
                event TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS exceptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id INTEGER NOT NULL REFERENCES runs(id),
                row_number INTEGER,
                kind TEXT NOT NULL,
                reason TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open' CHECK (
                    status IN ('open', 'resolved')
                ),
                created_at TEXT NOT NULL,
                resolved_at TEXT,
                resolution_note TEXT
            );

            CREATE TRIGGER IF NOT EXISTS audit_log_no_update
            BEFORE UPDATE ON audit_log
            BEGIN
                SELECT RAISE(ABORT, 'audit_log is append-only');
            END;

            CREATE TRIGGER IF NOT EXISTS audit_log_no_delete
            BEFORE DELETE ON audit_log
            BEGIN
                SELECT RAISE(ABORT, 'audit_log is append-only');
            END;
            """
        )
        self.connection.commit()

    @staticmethod
    def _dump_json(payload: Any) -> str:
        return json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
            default=_json_default,
        )

    @staticmethod
    def _row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    def start_run(
        self,
        statement_path: str | Path,
        statement_sha256: str,
        method: str,
        dry_run: bool,
    ) -> int:
        cursor = self.connection.execute(
            """
            INSERT INTO runs (
                started_at, statement_path, statement_sha256,
                method, dry_run, status
            ) VALUES (?, ?, ?, ?, ?, 'running')
            """,
            (
                _utc_now(),
                str(statement_path),
                statement_sha256,
                method,
                int(dry_run),
            ),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def set_run_method(self, run_id: int, method: str) -> None:
        self.connection.execute(
            "UPDATE runs SET method = ? WHERE id = ? AND status = 'running'",
            (method, run_id),
        )
        self.connection.commit()

    def finish_run(
        self,
        run_id: int,
        summary: dict[str, Any],
        status: str = "completed",
    ) -> None:
        if status not in {"completed", "aborted"}:
            raise ValueError("A finished run must be completed or aborted.")
        self.connection.execute(
            """
            UPDATE runs
            SET finished_at = ?, status = ?, summary_json = ?
            WHERE id = ?
            """,
            (_utc_now(), status, self._dump_json(summary), run_id),
        )
        self.connection.commit()

    def find_run_by_hash(self, statement_sha256: str) -> dict[str, Any] | None:
        row = self.connection.execute(
            """
            SELECT * FROM runs
            WHERE statement_sha256 = ? AND dry_run = 0
            ORDER BY id DESC LIMIT 1
            """,
            (statement_sha256,),
        ).fetchone()
        return self._row_dict(row)

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        row = self.connection.execute(
            "SELECT * FROM runs WHERE id = ?", (run_id,)
        ).fetchone()
        return self._row_dict(row)

    def log(
        self,
        run_id: int,
        row_number: int | None,
        event: str,
        payload: dict[str, Any],
    ) -> int:
        cursor = self.connection.execute(
            """
            INSERT INTO audit_log (run_id, ts, row_number, event, payload_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (run_id, _utc_now(), row_number, event, self._dump_json(payload)),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def open_exception(
        self,
        run_id: int,
        row_number: int | None,
        kind: str,
        reason: str,
        payload: dict[str, Any],
    ) -> int:
        fingerprint = _exception_fingerprint(kind, payload)
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            existing = self.connection.execute(
                """
                SELECT id FROM exceptions
                WHERE fingerprint = ? AND status = 'open'
                ORDER BY id LIMIT 1
                """,
                (fingerprint,),
            ).fetchone()
            if existing is not None:
                exception_id = int(existing["id"])
                self.connection.execute(
                    """
                    INSERT INTO audit_log (
                        run_id, ts, row_number, event, payload_json
                    ) VALUES (?, ?, ?, 'exception_already_open', ?)
                    """,
                    (
                        run_id,
                        _utc_now(),
                        row_number,
                        self._dump_json(
                            {
                                "exception_id": exception_id,
                                "fingerprint": fingerprint,
                            }
                        ),
                    ),
                )
                self.connection.commit()
                return exception_id

            cursor = self.connection.execute(
                """
                INSERT INTO exceptions (
                    run_id, row_number, kind, reason, payload_json,
                    fingerprint, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'open', ?)
                """,
                (
                    run_id,
                    row_number,
                    kind,
                    reason,
                    self._dump_json(payload),
                    fingerprint,
                    _utc_now(),
                ),
            )
            self.connection.commit()
            return int(cursor.lastrowid)
        except Exception:
            self.connection.rollback()
            raise

    def list_exceptions(
        self,
        status: str | None = "open",
        run_id: int | None = None,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM exceptions"
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            if status not in {"open", "resolved"}:
                raise ValueError("Exception status must be open or resolved.")
            clauses.append("status = ?")
            params.append(status)
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY id"
        return [
            dict(row)
            for row in self.connection.execute(query, params).fetchall()
        ]

    def get_exception(self, exception_id: int) -> dict[str, Any] | None:
        row = self.connection.execute(
            "SELECT * FROM exceptions WHERE id = ?", (exception_id,)
        ).fetchone()
        return self._row_dict(row)

    def resolve_exception(self, exception_id: int, note: str) -> bool:
        cursor = self.connection.execute(
            """
            UPDATE exceptions
            SET status = 'resolved', resolved_at = ?, resolution_note = ?
            WHERE id = ? AND status = 'open'
            """,
            (_utc_now(), note, exception_id),
        )
        self.connection.commit()
        return cursor.rowcount == 1

    def audit_for_run(self, run_id: int) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT * FROM audit_log WHERE run_id = ? ORDER BY id",
            (run_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
