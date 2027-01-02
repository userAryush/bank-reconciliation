import argparse
import json

from reconciler.store import Store


def _print_exception_table(rows: list[dict[str, object]]) -> None:
    print(f"{'ID':>5} {'Run':>5} {'Row':>5} {'Kind':<20} Reason")
    for row in rows:
        print(
            f"{row['id']:>5} "
            f"{row['run_id']:>5} "
            f"{str(row['row_number'] or '-'):>5} "
            f"{row['kind']:<20} "
            f"{row['reason']}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage reconciliation exceptions.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser("list")
    list_parser.add_argument("--all", action="store_true")

    show_parser = subparsers.add_parser("show")
    show_parser.add_argument("id", type=int)

    resolve_parser = subparsers.add_parser("resolve")
    resolve_parser.add_argument("id", type=int)
    resolve_parser.add_argument("--note", required=True)

    args = parser.parse_args(argv)
    with Store() as store:
        if args.command == "list":
            status = None if args.all else "open"
            _print_exception_table(store.list_exceptions(status=status))
            return 0

        if args.command == "show":
            exception = store.get_exception(args.id)
            if exception is None:
                print(f"Exception {args.id} was not found.")
                return 1
            print(
                json.dumps(
                    exception,
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

        if not store.resolve_exception(args.id, args.note):
            print(f"Open exception {args.id} was not found.")
            return 1
        print(f"Exception {args.id} resolved.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
