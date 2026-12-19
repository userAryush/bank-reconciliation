import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import pandas as pd
from pydantic import ValidationError

from reconciler.models import Transaction

_GERMAN_AMOUNT_PATTERN = re.compile(
    r"-?(?:\d{1,3}(?:\.\d{3})+|\d+),\d{2}"
)
_REQUIRED_COLUMNS = (
    "Buchungstag",
    "Auftraggeber",
    "Verwendungszweck",
    "Betrag",
)


@dataclass
class ParseResult:
    transactions: list[Transaction]
    rejects: list[dict[str, Any]]


def parse_german_amount(value: str) -> Decimal:
    """Parse a German-formatted amount without converting through float."""
    if not isinstance(value, str):
        raise ValueError("Amount must be a string in German number format")

    normalized = value.strip()
    normalized = re.sub(r"\s*(?:EUR|€)\s*$", "", normalized, flags=re.IGNORECASE)
    normalized = normalized.strip()
    if not normalized:
        raise ValueError("Amount must not be empty")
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


def parse_bank_csv(path: str | Path) -> ParseResult:
    dataframe = pd.read_csv(
        path,
        sep=";",
        dtype=str,
        encoding="utf-8-sig",
        keep_default_na=False,
    )
    missing_columns = [
        column for column in _REQUIRED_COLUMNS if column not in dataframe.columns
    ]
    if missing_columns:
        columns = ", ".join(missing_columns)
        raise ValueError(f"Bank CSV is missing required columns: {columns}")

    transactions: list[Transaction] = []
    rejects: list[dict[str, Any]] = []

    for row_number, (_, row) in enumerate(dataframe.iterrows(), start=1):
        raw_row = row.to_dict()
        try:
            transaction = Transaction(
                row_number=row_number,
                booking_date=parse_german_date(raw_row["Buchungstag"]),
                payer_name=raw_row["Auftraggeber"],
                reference_text=raw_row["Verwendungszweck"],
                amount=parse_german_amount(raw_row["Betrag"]),
            )
        except (ValueError, ValidationError) as exc:
            rejects.append(
                {
                    "row_number": row_number,
                    "raw_row": raw_row,
                    "error": str(exc),
                }
            )
        else:
            transactions.append(transaction)

    return ParseResult(transactions=transactions, rejects=rejects)
