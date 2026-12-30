from collections import Counter
from itertools import zip_longest
from pathlib import Path

from dotenv import load_dotenv

from reconciler.models import Transaction
from reconciler.parsers.csv_parser import parse_bank_csv
from reconciler.parsers.gemini_client import GeminiClient
from reconciler.parsers.statement import parse_statement


def _comparison_key(transaction: Transaction) -> tuple[object, ...]:
    return (
        transaction.booking_date,
        transaction.payer_name,
        " ".join(transaction.reference_text.split()),
        transaction.amount,
    )


def _format_transaction(transaction: Transaction | None) -> str:
    if transaction is None:
        return "(no row)"
    return (
        f"date={transaction.booking_date}, payer={transaction.payer_name!r}, "
        f"reference={transaction.reference_text!r}, amount={transaction.amount}"
    )


def _print_comparison(
    csv_transactions: list[Transaction],
    llm_transactions: list[Transaction],
) -> None:
    differences: list[tuple[int, Transaction | None, Transaction | None]] = []
    identical_count = 0
    for row_index, (csv_row, llm_row) in enumerate(
        zip_longest(csv_transactions, llm_transactions), start=1
    ):
        if (
            csv_row is not None
            and llm_row is not None
            and _comparison_key(csv_row) == _comparison_key(llm_row)
        ):
            identical_count += 1
        else:
            differences.append((row_index, csv_row, llm_row))

    print(f"Identical rows: {identical_count}")
    print(f"Different rows: {len(differences)}")
    for row_index, csv_row, llm_row in differences[:5]:
        print(
            f"Difference at position {row_index}:\n"
            f"  CSV: {_format_transaction(csv_row)}\n"
            f"  LLM: {_format_transaction(llm_row)}"
        )

    remaining_llm_rows = Counter(
        _comparison_key(transaction) for transaction in llm_transactions
    )
    missing_csv_rows: list[int] = []
    for transaction in csv_transactions:
        key = _comparison_key(transaction)
        if remaining_llm_rows[key]:
            remaining_llm_rows[key] -= 1
        else:
            missing_csv_rows.append(transaction.row_number)
    print(f"CSV rows missing from LLM result: {missing_csv_rows}")


def main() -> None:
    project_root = Path(__file__).resolve().parents[1]
    load_dotenv(project_root / "bank_erp" / ".env")

    llm_client = GeminiClient()
    llm_result = parse_statement(
        project_root / "data" / "output" / "bank_statement_b.pdf",
        llm_client,
    )
    csv_result = parse_bank_csv(
        project_root / "data" / "output" / "bank_statement.csv"
    )

    print(f"Method: {llm_result.method}")
    print(f"Transactions: {len(llm_result.transactions)}")
    print(f"Rejects: {len(llm_result.rejects)}")
    print(f"Warnings: {llm_result.warnings}")
    print(f"API calls: {llm_client.api_calls}")
    _print_comparison(csv_result.transactions, llm_result.transactions)


if __name__ == "__main__":
    main()
