"""Parse supported table-layout PDF bank statements."""

import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import pdfplumber

from reconciler.models import Transaction
from reconciler.parsers.common import (
    ParseResult,
    parse_german_amount,
    parse_transaction_row,
)
from reconciler.parsers.errors import UnsupportedLayoutError

_TABLE_HEADERS = (
    "Buchungstag",
    "Auftraggeber",
    "Verwendungszweck",
    "Betrag",
)
_DATE_CELL_PATTERN = re.compile(r"\d{2}\.\d{2}\.\d{4}")
_COUNT_PATTERN = re.compile(r"Anzahl\s+Buchungen\s*:\s*(\d+)", re.IGNORECASE)
_TOTAL_PATTERN = re.compile(
    r"Summe\s+Eingänge\s*:\s*"
    r"(-?(?:\d{1,3}(?:\.\d{3})+|\d+),\d{2})\s*EUR\b",
    re.IGNORECASE,
)


def _normalize_cell(cell: Any) -> str:
    return " ".join(str(cell or "").split())


def _is_header(row: list[Any]) -> bool:
    return tuple(_normalize_cell(cell) for cell in row[:4]) == _TABLE_HEADERS


def check_control_totals(
    page_text: str, transactions: list[Transaction]
) -> list[str]:
    """Compare PDF control totals with parsed transaction count and amounts."""
    count_match = _COUNT_PATTERN.search(page_text)
    total_match = _TOTAL_PATTERN.search(page_text)
    if count_match is None and total_match is None:
        return ["no control totals found"]

    warnings: list[str] = []
    if count_match is None:
        warnings.append("Missing control total: Anzahl Buchungen")
    else:
        stated_count = int(count_match.group(1))
        if stated_count != len(transactions):
            warnings.append(
                f"Booking count mismatch: statement says {stated_count}, "
                f"parsed {len(transactions)}"
            )

    if total_match is None:
        warnings.append("Missing control total: Summe Eingänge")
    else:
        stated_total = parse_german_amount(total_match.group(1))
        parsed_total = sum(
            (transaction.amount for transaction in transactions),
            Decimal("0"),
        )
        if stated_total != parsed_total:
            warnings.append(
                f"Amount total mismatch: statement says {total_match.group(1)} EUR, "
                f"parsed {parsed_total} EUR"
            )
    return warnings


def _is_data_row(row: list[Any]) -> bool:
    return len(row) >= len(_TABLE_HEADERS) and bool(
        _DATE_CELL_PATTERN.fullmatch(_normalize_cell(row[0]))
    )


def parse_bank_pdf(path: str | Path) -> ParseResult:
    """Extract table rows from a statement PDF into transactions and rejects."""
    transactions: list[Transaction] = []
    rejects: list[dict[str, Any]] = []
    page_texts: list[str] = []
    recognized_table = False
    row_number = 0

    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            page_texts.append(page.extract_text() or "")
            for table in page.extract_tables() or []:
                table_header_found = False
                for row in table:
                    if _is_header(row):
                        recognized_table = True
                        table_header_found = True
                        continue
                    if not table_header_found or not _is_data_row(row):
                        continue

                    row_number += 1
                    normalized_row = [_normalize_cell(cell) for cell in row]
                    raw_row = {
                        column: normalized_row[index]
                        for index, column in enumerate(_TABLE_HEADERS)
                    }
                    result = parse_transaction_row(raw_row, row_number)
                    if isinstance(result, Transaction):
                        transactions.append(result)
                    else:
                        rejects.append(result)

    if not recognized_table:
        raise UnsupportedLayoutError(
            "PDF does not contain a recognizable bank transaction table."
        )
    if not transactions and not rejects:
        raise UnsupportedLayoutError(
            "PDF contains a transaction-table header but no transaction rows."
        )

    warnings = check_control_totals("\n".join(page_texts), transactions)
    return ParseResult(
        transactions=transactions,
        rejects=rejects,
        warnings=warnings,
    )
