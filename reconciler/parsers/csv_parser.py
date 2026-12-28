from pathlib import Path
from typing import Any

import pandas as pd

from reconciler.models import Transaction
from reconciler.parsers.common import (
    ParseResult,
    parse_german_amount,
    parse_german_date,
    parse_transaction_row,
)

__all__ = [
    "ParseResult",
    "parse_bank_csv",
    "parse_german_amount",
    "parse_german_date",
]

_REQUIRED_COLUMNS = (
    "Buchungstag",
    "Auftraggeber",
    "Verwendungszweck",
    "Betrag",
)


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
        result = parse_transaction_row(raw_row, row_number)
        if isinstance(result, Transaction):
            transactions.append(result)
        else:
            rejects.append(result)

    return ParseResult(transactions=transactions, rejects=rejects)
