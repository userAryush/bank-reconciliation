import argparse
from pathlib import Path

from dotenv import load_dotenv

from reconciler.erp_client import ERPAuthError, ERPClient
from reconciler.pipeline import (
    AlreadyProcessedError,
    format_summary,
    run_pipeline,
)
from reconciler.store import Store


def _load_environment(project_root: Path) -> None:
    candidates = (
        project_root / "bank_erp" / ".env",
        project_root / ".env",
    )
    env_file = next((path for path in candidates if path.is_file()), None)
    if env_file is not None:
        load_dotenv(env_file)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run bank reconciliation.")
    parser.add_argument("statement", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--allow-reprocess", action="store_true")
    parser.add_argument("--db", type=Path)
    parser.add_argument("--use-llm", action="store_true")
    args = parser.parse_args(argv)

    project_root = Path(__file__).resolve().parents[1]
    _load_environment(project_root)

    llm_client = None
    erp_client = None
    with Store(args.db) as store:
        try:
            erp_client = ERPClient.from_env()
            if args.use_llm:
                from reconciler.parsers.gemini_client import GeminiClient

                llm_client = GeminiClient()
            summary = run_pipeline(
                args.statement,
                erp_client,
                store,
                llm_client=llm_client,
                dry_run=args.dry_run,
                allow_reprocess=args.allow_reprocess,
            )
        except AlreadyProcessedError as exc:
            print(
                f"{exc} Use --allow-reprocess to process this statement again."
            )
            return 2
        except ERPAuthError as exc:
            print(f"Run aborted: {exc}")
            return 1
        except Exception as exc:
            print(f"Run failed: {type(exc).__name__}: {exc}")
            return 1
        finally:
            if erp_client is not None:
                erp_client.close()

        print(format_summary(summary))
        print(f"Run id: {summary.run_id}")
        print(
            "Open exceptions: "
            f"{len(store.list_exceptions(status='open', run_id=summary.run_id))}"
        )
        return 0 if summary.status == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
