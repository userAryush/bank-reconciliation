import csv
import json
import re
from pathlib import Path

import pdfplumber
import pytest

from data.generate_pdfs import generate_pdfs
from reconciler.parsers.csv_parser import parse_bank_csv
from reconciler.parsers.errors import LLMError, UnsupportedLayoutError
from reconciler.parsers.llm_fallback import LLMClient, extract_pdf_with_llm
from reconciler.parsers.statement import parse_statement

_BLOCK_ROW_PATTERN = re.compile(
    r"(?ms)^(\d{2}\.\d{2}\.\d{4})\s+(.*?)\s*\n"
    r"Verwendungszweck:\s*(.*?)\s*\n"
    r"Betrag:\s*\+?(-?(?:\d{1,3}(?:\.\d{3})+|\d+),\d{2})\s+EUR\b"
)


class RegexLLMClient:
    def __init__(
        self,
        *,
        invalid_json: bool = False,
        fenced: bool = False,
        change_first_amount: bool = False,
    ) -> None:
        self.invalid_json = invalid_json
        self.fenced = fenced
        self.change_first_amount = change_first_amount
        self.amount_changed = False
        self.calls = 0

    def extract_rows(self, page_text: str, page_number: int) -> str:
        self.calls += 1
        if self.invalid_json:
            return "this is not JSON"

        rows = [
            {
                "booking_date": match.group(1),
                "payer_name": " ".join(match.group(2).split()),
                "reference_text": " ".join(match.group(3).split()),
                "amount": match.group(4),
            }
            for match in _BLOCK_ROW_PATTERN.finditer(page_text)
        ]
        if self.change_first_amount and rows and not self.amount_changed:
            rows[0]["amount"] = "987.654.321,09"
            self.amount_changed = True
        response = json.dumps({"rows": rows}, ensure_ascii=False)
        return f"```json\n{response}\n```" if self.fenced else response


class CsvBackedLayoutAClient:
    def __init__(self, source_rows: list[dict[str, str]], drop_first: bool = False) -> None:
        self.source_rows = source_rows
        self.drop_first = drop_first
        self.dropped = False

    def extract_rows(self, page_text: str, page_number: int) -> str:
        normalized_page = " ".join(page_text.split())
        rows = []
        for source_row in self.source_rows:
            raw_row = {
                "booking_date": source_row["Buchungstag"],
                "payer_name": source_row["Auftraggeber"],
                "reference_text": source_row["Verwendungszweck"],
                "amount": source_row["Betrag"],
            }
            if all(
                " ".join(value.split()) in normalized_page
                for value in raw_row.values()
            ):
                if self.drop_first and not self.dropped:
                    self.dropped = True
                    continue
                rows.append(raw_row)
        return json.dumps({"rows": rows}, ensure_ascii=False)


@pytest.fixture
def statement_pdfs(tmp_path: Path) -> tuple[Path, Path]:
    table_pdf, block_pdf = generate_pdfs(
        Path("data/output/bank_statement.csv"), tmp_path
    )
    return table_pdf, block_pdf


def _read_csv_rows() -> list[dict[str, str]]:
    with Path("data/output/bank_statement.csv").open(
        encoding="utf-8-sig", newline=""
    ) as source:
        return list(csv.DictReader(source, delimiter=";"))


def test_layout_b_fallback_matches_csv(statement_pdfs: tuple[Path, Path]) -> None:
    _, block_pdf = statement_pdfs
    client = RegexLLMClient()

    result = parse_statement(block_pdf, client)
    csv_result = parse_bank_csv("data/output/bank_statement.csv")

    assert len(result.transactions) == 120
    for llm_transaction, csv_transaction in zip(
        result.transactions, csv_result.transactions
    ):
        assert llm_transaction.row_number == csv_transaction.row_number
        assert llm_transaction.booking_date == csv_transaction.booking_date
        assert llm_transaction.payer_name == csv_transaction.payer_name
        assert re.sub(r"\s+", " ", llm_transaction.reference_text).strip() == re.sub(
            r"\s+", " ", csv_transaction.reference_text
        ).strip()
        assert llm_transaction.amount == csv_transaction.amount
    assert result.method == "llm"
    assert "Extracted by LLM fallback; verify before booking." in result.warnings


def test_invalid_json_rejects_each_nonblank_page(
    statement_pdfs: tuple[Path, Path],
) -> None:
    _, block_pdf = statement_pdfs
    client = RegexLLMClient(invalid_json=True)

    result = extract_pdf_with_llm(block_pdf, client)

    with pdfplumber.open(block_pdf) as pdf:
        nonblank_pages = sum(bool((page.extract_text() or "").strip()) for page in pdf.pages)
    assert len(result.transactions) == 0
    assert len(result.rejects) == nonblank_pages
    assert all(reject["row_number"] == 0 for reject in result.rejects)
    assert all(reject["raw_row"]["page_number"] > 0 for reject in result.rejects)


def test_json_fenced_response_is_accepted(statement_pdfs: tuple[Path, Path]) -> None:
    _, block_pdf = statement_pdfs

    result = extract_pdf_with_llm(block_pdf, RegexLLMClient(fenced=True))

    assert len(result.transactions) == 120
    assert result.rejects == []


def test_ungrounded_amount_rejects_only_its_row(
    statement_pdfs: tuple[Path, Path],
) -> None:
    _, block_pdf = statement_pdfs

    result = extract_pdf_with_llm(
        block_pdf,
        RegexLLMClient(change_first_amount=True),
    )

    assert len(result.transactions) == 119
    assert len(result.rejects) == 1
    assert result.rejects[0]["error"] == "not found in source text: amount"


def test_missing_row_triggers_control_total_warning(
    statement_pdfs: tuple[Path, Path],
) -> None:
    table_pdf, _ = statement_pdfs
    client = CsvBackedLayoutAClient(_read_csv_rows(), drop_first=True)

    result = extract_pdf_with_llm(table_pdf, client)

    assert len(result.transactions) < 120
    assert client.dropped
    assert any("Booking count mismatch" in warning for warning in result.warnings)


def test_supported_layout_does_not_call_llm(statement_pdfs: tuple[Path, Path]) -> None:
    table_pdf, _ = statement_pdfs
    client = RegexLLMClient()

    result = parse_statement(table_pdf, client)

    assert len(result.transactions) == 120
    assert result.method == "rules"
    assert client.calls == 0


def test_csv_statement_dispatches_to_csv_parser() -> None:
    result = parse_statement("data/output/bank_statement.csv")

    assert result.transactions == parse_bank_csv(
        "data/output/bank_statement.csv"
    ).transactions
    assert result.method == "rules"


def test_unsupported_layout_without_client_raises(
    statement_pdfs: tuple[Path, Path],
) -> None:
    _, block_pdf = statement_pdfs

    with pytest.raises(UnsupportedLayoutError):
        parse_statement(block_pdf)


def test_max_pages_limit_is_enforced(statement_pdfs: tuple[Path, Path]) -> None:
    _, block_pdf = statement_pdfs

    with pytest.raises(ValueError, match="max_pages"):
        extract_pdf_with_llm(block_pdf, RegexLLMClient(), max_pages=1)


class PageTwoLLMErrorClient(RegexLLMClient):
    def extract_rows(self, page_text: str, page_number: int) -> str:
        self.calls += 1
        if page_number == 2:
            raise LLMError("provider unavailable on page 2")
        return super().extract_rows(page_text, page_number)


class PageThreeCallLimitClient(RegexLLMClient):
    def __init__(self) -> None:
        super().__init__()
        self.called_pages: list[int] = []

    def extract_rows(self, page_text: str, page_number: int) -> str:
        self.called_pages.append(page_number)
        self.calls += 1
        if page_number == 3:
            raise LLMError("Gemini API call limit reached.")
        return super().extract_rows(page_text, page_number)


def test_llm_error_on_one_page_rejects_only_that_page(
    statement_pdfs: tuple[Path, Path],
) -> None:
    _, block_pdf = statement_pdfs
    client = PageTwoLLMErrorClient()

    result = extract_pdf_with_llm(block_pdf, client)

    page_two_rejects = [
        reject
        for reject in result.rejects
        if reject["raw_row"]["page_number"] == 2
    ]
    assert len(page_two_rejects) == 1
    assert page_two_rejects[0]["row_number"] == 0
    assert "provider unavailable on page 2" in page_two_rejects[0]["error"]
    assert len(result.rejects) == 1


def test_call_limit_stops_calls_and_rejects_remaining_pages(
    statement_pdfs: tuple[Path, Path],
) -> None:
    _, block_pdf = statement_pdfs
    client = PageThreeCallLimitClient()

    result = extract_pdf_with_llm(block_pdf, client)

    with pdfplumber.open(block_pdf) as pdf:
        page_count = len(pdf.pages)

    assert client.called_pages == [1, 2, 3]
    assert len(result.rejects) == page_count - 2
    assert [
        reject["raw_row"]["page_number"] for reject in result.rejects
    ] == list(range(3, page_count + 1))
