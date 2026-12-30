"""LLM-assisted extraction for bank statements with unsupported PDF layouts."""

import json
import re
from pathlib import Path
from typing import Any, Protocol

import pdfplumber
from pydantic import BaseModel, ValidationError

from reconciler.models import Transaction
from reconciler.parsers.common import ParseResult, parse_transaction_row
from reconciler.parsers.errors import LLMError
from reconciler.parsers.pdf_parser import check_control_totals


class LLMClient(Protocol):
    def extract_rows(self, page_text: str, page_number: int) -> str:
        """Return the model's raw text response for one PDF page."""
        ...


class RawRow(BaseModel):
    booking_date: str
    payer_name: str
    reference_text: str
    amount: str


class ExtractionResponse(BaseModel):
    rows: list[RawRow]


_JSON_FENCE_PATTERN = re.compile(
    r"\A\s*```(?:json)?\s*(.*?)\s*```\s*\Z",
    re.IGNORECASE | re.DOTALL,
)


def _strip_json_fence(response: str) -> str:
    match = _JSON_FENCE_PATTERN.fullmatch(response)
    return match.group(1) if match else response


def _collapse_whitespace(value: str) -> str:
    return " ".join(value.split())


def extract_pdf_with_llm(
    path: str | Path,
    client: LLMClient,
    max_pages: int = 20,
) -> ParseResult:
    """Extract transactions from an unsupported statement PDF using an LLM."""
    transactions: list[Transaction] = []
    rejects: list[dict[str, Any]] = []
    page_texts: list[str] = []
    row_number = 0

    with pdfplumber.open(path) as pdf:
        if len(pdf.pages) > max_pages:
            raise ValueError(
                f"PDF has {len(pdf.pages)} pages, exceeding max_pages={max_pages}"
            )

        for page_number, page in enumerate(pdf.pages, start=1):
            page_text = page.extract_text() or ""
            page_texts.append(page_text)
            if not page_text.strip():
                continue

            try:
                response_text = client.extract_rows(page_text, page_number)
            except LLMError as exc:
                rejects.append(
                    {
                        "row_number": 0,
                        "raw_row": {"page_number": page_number},
                        "error": str(exc),
                    }
                )
                message = str(exc).lower()
                if "limit" in message and "reach" in message:
                    for remaining_page_number in range(
                        page_number + 1, len(pdf.pages) + 1
                    ):
                        rejects.append(
                            {
                                "row_number": 0,
                                "raw_row": {
                                    "page_number": remaining_page_number
                                },
                                "error": str(exc),
                            }
                        )
                    break
                continue
            try:
                extraction = ExtractionResponse.model_validate(
                    json.loads(_strip_json_fence(response_text))
                )
            except json.JSONDecodeError as exc:
                rejects.append(
                    {
                        "row_number": 0,
                        "raw_row": {
                            "page_number": page_number,
                            "response": response_text[:300],
                        },
                        "error": f"Invalid LLM JSON response: {exc}",
                    }
                )
                continue
            except ValidationError as exc:
                rejects.append(
                    {
                        "row_number": 0,
                        "raw_row": {
                            "page_number": page_number,
                            "response": response_text[:300],
                        },
                        "error": f"Invalid LLM extraction response: {exc}",
                    }
                )
                continue

            normalized_page_text = _collapse_whitespace(page_text)
            for raw_row in extraction.rows:
                row_number += 1
                fields = (
                    ("booking_date", raw_row.booking_date),
                    ("payer_name", raw_row.payer_name),
                    ("reference_text", raw_row.reference_text),
                    ("amount", raw_row.amount),
                )
                missing_field = next(
                    (
                        field_name
                        for field_name, value in fields
                        if not _collapse_whitespace(value)
                        or _collapse_whitespace(value) not in normalized_page_text
                    ),
                    None,
                )
                if missing_field is not None:
                    rejects.append(
                        {
                            "row_number": row_number,
                            "raw_row": raw_row.model_dump(),
                            "error": f"not found in source text: {missing_field}",
                        }
                    )
                    continue

                result = parse_transaction_row(
                    {
                        "Buchungstag": raw_row.booking_date,
                        "Auftraggeber": raw_row.payer_name,
                        "Verwendungszweck": raw_row.reference_text,
                        "Betrag": raw_row.amount,
                    },
                    row_number,
                )
                if isinstance(result, Transaction):
                    transactions.append(result)
                else:
                    rejects.append(result)

    joined_text = "\n".join(page_texts)
    warnings = check_control_totals(joined_text, transactions)
    warnings.append("Extracted by LLM fallback; verify before booking.")
    return ParseResult(
        transactions=transactions,
        rejects=rejects,
        warnings=warnings,
        method="llm",
    )
