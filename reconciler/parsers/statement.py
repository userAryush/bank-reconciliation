"""Dispatch bank statement files to the appropriate parser."""

from pathlib import Path

from reconciler.parsers.common import ParseResult
from reconciler.parsers.csv_parser import parse_bank_csv
from reconciler.parsers.errors import UnsupportedLayoutError
from reconciler.parsers.llm_fallback import LLMClient, extract_pdf_with_llm
from reconciler.parsers.pdf_parser import parse_bank_pdf


def parse_statement(
    path: str | Path,
    llm_client: LLMClient | None = None,
) -> ParseResult:
    """Parse a CSV or PDF bank statement, optionally using an LLM as fallback."""
    statement_path = Path(path)
    extension = statement_path.suffix.lower()
    if extension == ".csv":
        return parse_bank_csv(statement_path)
    if extension == ".pdf":
        try:
            return parse_bank_pdf(statement_path)
        except UnsupportedLayoutError:
            if llm_client is None:
                raise
            return extract_pdf_with_llm(statement_path, llm_client)
    raise ValueError(f"Unsupported statement file extension: {extension or '(none)'}")
