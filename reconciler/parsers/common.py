"""Shared bank-statement row parsing and result types."""

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import ValidationError

from reconciler.models import Transaction

_GERMAN_AMOUNT_PATTERN = re.compile(r"-?(?:\d{1,3}(?:\.\d{3})+|\d+),\d{2}")


@dataclass
class ParseResult:
    """Parsed transactions, rejected source rows, and non-fatal warnings."""

    transactions: list[Transaction]
    rejects: list[dict[str, Any]]
    warnings: list[str] = field(default_factory=list)
    method: str = "rules"


def parse_german_amount(value: str) -> Decimal:
    """Parse a German-formatted amount without converting through float."""
    if not isinstance(value, str):
        raise ValueError("Amount must be a string in German number format")

    normalized = value.strip()
    normalized = re.sub(r"\s*(?:EUR|€)\s*$", "", normalized, flags=re.IGNORECASE)
    normalized = normalized.strip()
    if not normalized:
        raise ValueError("Amount must not be empty")
    if normalized.startswith("+"):
        normalized = normalized[1:].lstrip()
        if normalized.startswith(("+", "-")):
            raise ValueError(f"Invalid German amount: {value!r}")
    if not _GERMAN_AMOUNT_PATTERN.fullmatch(normalized):
        raise ValueError(f"Invalid German amount: {value!r}")

    try:
        return Decimal(normalized.replace(".", "").replace(",", "."))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid German amount: {value!r}") from exc


def parse_german_date(value: str) -> date:
    """Parse a strict German date in dd.mm.yyyy format."""
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{2}\.\d{2}\.\d{4}", value.strip()
    ):
        raise ValueError(f"Invalid German date: {value!r}; expected dd.mm.yyyy")

    try:
        return datetime.strptime(value.strip(), "%d.%m.%Y").date()
    except ValueError as exc:
        message = f"Invalid German date: {value!r}; expected a valid dd.mm.yyyy date"
        raise ValueError(message) from exc


def parse_transaction_row(
    raw_row: dict[str, Any], row_number: int
) -> Transaction | dict[str, Any]:
    """Parse a raw bank row, returning either a transaction or its reject."""
    try:
        transaction = Transaction(
            row_number=row_number,
            booking_date=parse_german_date(raw_row["Buchungstag"]),
            payer_name=raw_row["Auftraggeber"],
            reference_text=raw_row["Verwendungszweck"],
            amount=parse_german_amount(raw_row["Betrag"]),
        )
    except (KeyError, ValueError, ValidationError) as exc:
        return {
            "row_number": row_number,
            "raw_row": raw_row,
            "error": str(exc),
        }
    return transaction
