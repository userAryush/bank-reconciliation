import csv
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from reconciler.decision import decide_all
from reconciler.invoices import load_invoices_csv
from reconciler.matching.matcher import match_all
from reconciler.models import Transaction
from reconciler.parsers.csv_parser import parse_bank_csv


def _collapse_whitespace(value: str) -> str:
    return " ".join(value.split())


def _transaction_key(transaction: Transaction) -> tuple[object, ...]:
    return (
        transaction.booking_date,
        transaction.payer_name,
        _collapse_whitespace(transaction.reference_text),
        transaction.amount,
    )


def _canonicalize_ground_truth(
    transactions: list[Transaction],
    records: list[dict[str, str]],
) -> list[dict[str, str]]:
    transaction_rows_by_key: dict[tuple[object, ...], list[int]] = defaultdict(list)
    transaction_by_row = {
        transaction.row_number: transaction for transaction in transactions
    }
    for transaction in transactions:
        transaction_rows_by_key[_transaction_key(transaction)].append(
            transaction.row_number
        )

    record_bundles: dict[int, list[dict[str, str]]] = defaultdict(list)
    for record in records:
        tx_row = int(record["tx_row"])
        if tx_row not in transaction_by_row:
            raise ValueError(f"Ground truth references unknown transaction row {tx_row}")
        record_bundles[tx_row].append(record)

    canonical_records: list[dict[str, str]] = []
    for row_numbers in transaction_rows_by_key.values():
        sorted_rows = sorted(row_numbers)
        bundles: list[tuple[int, bool, list[dict[str, str]]]] = []
        for tx_row in sorted_rows:
            bundle = record_bundles.get(tx_row, [])
            if not bundle:
                raise ValueError(f"Ground truth is missing transaction row {tx_row}")
            duplicate = any(
                record["scenario"] == "duplicate"
                or record["expected_action"] == "reject_duplicate"
                for record in bundle
            )
            bundles.append((tx_row, duplicate, bundle))

        if len(bundles) != len(sorted_rows):
            raise ValueError("Ground-truth records do not match transaction groups")
        bundles.sort(key=lambda item: (item[1], item[0]))
        for row_number, (_, _, bundle) in zip(sorted_rows, bundles):
            for record in bundle:
                canonical_record = dict(record)
                canonical_record["tx_row"] = str(row_number)
                canonical_records.append(canonical_record)

    return canonical_records


def _load_ground_truth(
    records: list[dict[str, str]],
) -> tuple[
    dict[int, set[str]],
    dict[int, str],
    dict[int, dict[str, Decimal]],
    dict[int, str],
]:
    invoice_sets: dict[int, set[str]] = defaultdict(set)
    actions: dict[int, str] = {}
    amounts: dict[int, dict[str, Decimal]] = defaultdict(dict)
    scenarios: dict[int, str] = {}
    for row in records:
        tx_row = int(row["tx_row"])
        invoice_sets[tx_row].add(row["invoice_number"])
        actions[tx_row] = row["expected_action"]
        scenarios[tx_row] = row["scenario"]
        amounts[tx_row][row["invoice_number"]] = Decimal(row["amount_applied"])
    return dict(invoice_sets), actions, dict(amounts), scenarios


def main() -> None:
    project_root = Path(__file__).resolve().parents[1]
    output_dir = project_root / "data" / "output"
    transactions = parse_bank_csv(
        output_dir / "bank_statement.csv"
    ).transactions
    invoices = load_invoices_csv(output_dir / "open_invoices.csv")
    match_results = match_all(transactions, invoices)
    decisions = decide_all(
        transactions,
        match_results,
        invoices,
        method="rules",
    )

    ground_truth_path = output_dir / "ground_truth.csv"
    with ground_truth_path.open("r", encoding="utf-8", newline="") as source:
        records = list(csv.DictReader(source))
    canonical_records = _canonicalize_ground_truth(transactions, records)
    expected_invoices, expected_actions, expected_amounts, scenarios = (
        _load_ground_truth(canonical_records)
    )
    decisions_by_row = {
        decision.row_number: decision for decision in decisions
    }

    print(
        f"{'Scenario':<18} "
        f"{'Exp auto':>9} {'Exp review':>11} {'Exp reject':>11} "
        f"{'Pred auto':>10} {'Pred review':>12} {'Pred reject':>12}"
    )

    def print_action_counts(label: str, rows: list[int]) -> None:
        expected_counts = Counter(expected_actions[row] for row in rows)
        predicted_counts = Counter(
            decisions_by_row[row].action for row in rows
        )
        print(
            f"{label:<18} "
            f"{expected_counts['auto_book']:>9} "
            f"{expected_counts['review']:>11} "
            f"{expected_counts['reject_duplicate']:>11} "
            f"{predicted_counts['auto_book']:>10} "
            f"{predicted_counts['review']:>12} "
            f"{predicted_counts['reject_duplicate']:>12}"
        )

    for scenario in sorted(set(scenarios.values())):
        print_action_counts(
            scenario,
            sorted(row for row, row_scenario in scenarios.items()
                   if row_scenario == scenario),
        )
    print_action_counts("TOTAL", sorted(expected_actions))

    transaction_by_row = {
        transaction.row_number: transaction
        for transaction in transactions
    }
    wrong_auto_books: list[tuple[object, str, set[str], dict[str, Decimal]]] = []
    missed_auto_books: list[int] = []
    amount_applied_mismatches: list[int] = []

    for decision in decisions:
        tx_row = decision.row_number
        expected_action = expected_actions.get(tx_row)
        if decision.action == "auto_book":
            wrong = (
                expected_action != "auto_book"
                or set(decision.invoice_numbers)
                != expected_invoices.get(tx_row, set())
                or decision.amounts_applied
                != expected_amounts.get(tx_row, {})
            )
            if wrong:
                transaction = transaction_by_row[tx_row]
                wrong_auto_books.append(
                    (
                        transaction,
                        expected_action or "unknown",
                        expected_invoices.get(tx_row, set()),
                        decision.amounts_applied,
                    )
                )
            if decision.amounts_applied != expected_amounts.get(tx_row, {}):
                amount_applied_mismatches.append(tx_row)
        if (
            expected_action == "auto_book"
            and decision.action == "review"
        ):
            missed_auto_books.append(tx_row)

    automation_rate = (
        sum(decision.action == "auto_book" for decision in decisions)
        / len(decisions)
        if decisions
        else 0.0
    )

    print(f"\nWrong auto-books: {len(wrong_auto_books)}")
    print(
        f"{'Payer':<34} {'Text':<64} "
        f"{'Expected action / invoices / amounts':<78} "
        "Predicted action / invoices / amounts"
    )
    for transaction, expected_action, expected, predicted in wrong_auto_books[:10]:
        tx_row = transaction.row_number
        expected_value = (
            f"{expected_action} / {','.join(sorted(expected))} / "
            f"{expected_amounts.get(tx_row, {})}"
        )
        decision = decisions_by_row[tx_row]
        predicted_value = (
            f"{decision.action} / {','.join(sorted(decision.invoice_numbers))} / "
            f"{decision.amounts_applied}"
        )
        print(
            f"{transaction.payer_name:<34} "
            f"{transaction.reference_text:<64} "
            f"{expected_value:<78} "
            f"{predicted_value}"
        )
    print(f"Missed auto-books: {len(missed_auto_books)}")
    print(f"Amount-applied mismatches: {len(amount_applied_mismatches)}")
    print(f"Automation rate: {automation_rate:.2%}")


if __name__ == "__main__":
    main()
