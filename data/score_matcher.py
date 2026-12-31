import csv
from collections import Counter, defaultdict
from pathlib import Path

from reconciler.invoices import load_invoices_csv
from reconciler.matching.matcher import (
    CONFIDENCE_HIGH,
    match_all,
)
from reconciler.parsers.csv_parser import parse_bank_csv


def _load_ground_truth(path: Path) -> dict[int, set[str]]:
    expected: dict[int, set[str]] = defaultdict(set)
    with path.open("r", encoding="utf-8", newline="") as source:
        for row in csv.DictReader(source):
            expected[int(row["tx_row"])].add(row["invoice_number"])
    return dict(expected)


def _group_ground_truth(path: Path) -> dict[str, dict[int, set[str]]]:
    scenarios: dict[str, dict[int, set[str]]] = defaultdict(
        lambda: defaultdict(set)
    )
    with path.open("r", encoding="utf-8", newline="") as source:
        for row in csv.DictReader(source):
            scenarios[row["scenario"]][int(row["tx_row"])].add(
                row["invoice_number"]
            )
    return {
        scenario: dict(rows)
        for scenario, rows in scenarios.items()
    }


def main() -> None:
    project_root = Path(__file__).resolve().parents[1]
    output_dir = project_root / "data" / "output"

    transactions = parse_bank_csv(
        output_dir / "bank_statement.csv"
    ).transactions
    invoices = load_invoices_csv(output_dir / "open_invoices.csv")
    results = match_all(transactions, invoices)
    ground_truth = _load_ground_truth(output_dir / "ground_truth.csv")
    scenarios = _group_ground_truth(output_dir / "ground_truth.csv")

    transaction_by_row = {
        transaction.row_number: transaction for transaction in transactions
    }

    print(
        f"{'Scenario':<18} {'Transactions':>13} "
        f"{'Correct':>8} {'Wrong':>8} {'No-match':>9}"
    )
    for scenario in sorted(scenarios):
        rows = scenarios[scenario]
        correct = 0
        wrong = 0
        no_match = 0
        for tx_row in rows:
            result = next(
                (item for item in results if item.row_number == tx_row),
                None,
            )
            predicted = set(result.invoice_numbers if result else [])
            if not predicted:
                no_match += 1
            if predicted == rows[tx_row]:
                correct += 1
            else:
                wrong += 1
        print(
            f"{scenario:<18} {len(rows):>13} "
            f"{correct:>8} {wrong:>8} {no_match:>9}"
        )

    print(
        "\nScenario confidence and amount status"
    )
    print(
        f"{'Scenario':<18} {'>=0.90':>8} {'0.50-0.89':>11} "
        f"{'<0.50':>8} {'exact':>7} {'sum_exact':>11} "
        f"{'partial':>9} {'over':>6} {'mismatch':>10} {'unknown':>9}"
    )
    for scenario in sorted(scenarios):
        scenario_rows = scenarios[scenario]
        scenario_results = [
            result
            for result in results
            if result.row_number in scenario_rows
        ]
        top_band = sum(
            result.confidence >= CONFIDENCE_HIGH
            for result in scenario_results
        )
        middle_band = sum(
            0.50 <= result.confidence < CONFIDENCE_HIGH
            for result in scenario_results
        )
        low_band = sum(
            result.confidence < 0.50
            for result in scenario_results
        )
        status_counts = Counter(
            result.amount_status for result in scenario_results
        )
        print(
            f"{scenario:<18} {top_band:>8} {middle_band:>11} "
            f"{low_band:>8} "
            f"{status_counts['exact']:>7} "
            f"{status_counts['sum_exact']:>11} "
            f"{status_counts['partial']:>9} "
            f"{status_counts['over']:>6} "
            f"{status_counts['mismatch']:>10} "
            f"{status_counts['unknown']:>9}"
        )

    confident_wrong: list[tuple[object, object, set[str], set[str]]] = []
    for result in results:
        expected = ground_truth.get(result.row_number, set())
        predicted = set(result.invoice_numbers)
        if result.confidence >= CONFIDENCE_HIGH and predicted != expected:
            transaction = transaction_by_row[result.row_number]
            confident_wrong.append(
                (
                    transaction,
                    result,
                    expected,
                    predicted,
                )
            )

    print(
        "\nConfident-but-wrong "
        f"(confidence >= {CONFIDENCE_HIGH:.2f}): "
        f"{len(confident_wrong)}"
    )
    print(f"{'Payer':<30} {'Text':<45} {'Expected':<30} {'Predicted'}")
    for transaction, _, expected, predicted in confident_wrong[:10]:
        print(
            f"{transaction.payer_name:<30} "
            f"{transaction.reference_text[:43]:<45} "
            f"{','.join(sorted(expected)):<30} "
            f"{','.join(sorted(predicted))}"
        )


if __name__ == "__main__":
    main()
