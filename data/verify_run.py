import argparse
import json
import os
from decimal import Decimal
from pathlib import Path
from urllib.parse import urljoin

import httpx
from dotenv import load_dotenv

from reconciler.store import Store


def _load_environment(project_root: Path) -> None:
    for candidate in (
        project_root / "bank_erp" / ".env",
        project_root / ".env",
    ):
        if candidate.is_file():
            load_dotenv(candidate)
            return


def _fetch_all_payments(base_url: str, token: str) -> list[dict[str, object]]:
    headers = {"Authorization": f"Token {token}"}
    url = urljoin(base_url.rstrip("/") + "/", "api/payments/")
    payments: list[dict[str, object]] = []
    with httpx.Client(timeout=10.0, headers=headers) as client:
        while url:
            response = client.get(url)
            if response.status_code in (401, 403):
                raise RuntimeError(
                    f"ERP authentication failed with status {response.status_code}."
                )
            response.raise_for_status()
            payload = response.json()
            if isinstance(payload, list):
                payments.extend(payload)
                break
            if not isinstance(payload, dict) or not isinstance(
                payload.get("results"), list
            ):
                raise RuntimeError("ERP returned an unsupported payments response.")
            payments.extend(payload["results"])
            next_url = payload.get("next")
            if next_url:
                candidate = httpx.URL(urljoin(str(response.url), str(next_url)))
                initial = httpx.URL(base_url)
                if (
                    (candidate.scheme, candidate.host, candidate.port)
                    != (initial.scheme, initial.host, initial.port)
                ):
                    raise RuntimeError(
                        "ERP pagination returned a URL outside the configured service."
                    )
                url = str(candidate)
            else:
                break
    return payments


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify a reconciliation run.")
    parser.add_argument("run_id", type=int)
    args = parser.parse_args(argv)

    project_root = Path(__file__).resolve().parents[1]
    _load_environment(project_root)
    base_url = os.getenv("ERP_URL")
    token = os.getenv("ERP_TOKEN")
    if not base_url or not token:
        print("ERP_URL and ERP_TOKEN must be configured.")
        return 1

    try:
        with Store() as store:
            run = store.get_run(args.run_id)
            if run is None:
                print(f"Run {args.run_id} was not found.")
                return 1
            audited_amounts: list[Decimal] = []
            for entry in store.audit_for_run(args.run_id):
                if entry["event"] not in {"booked", "replayed"}:
                    continue
                payload = json.loads(entry["payload_json"])
                audited_amounts.append(Decimal(payload["amount"]))

        payments = _fetch_all_payments(base_url, token)
    except Exception as exc:
        print(f"Verification failed: {type(exc).__name__}.")
        return 1

    audit_count = len(audited_amounts)
    audit_total = sum(audited_amounts, Decimal("0"))
    erp_total = sum(
        (Decimal(str(payment["amount"])) for payment in payments),
        Decimal("0"),
    )
    erp_count = len(payments)

    print(f"Audit log: count={audit_count}, total={audit_total}")
    print(f"ERP payments: count={erp_count}, total={erp_total}")
    print(f"Count: {'MATCH' if audit_count == erp_count else 'MISMATCH'}")
    print(f"Sum: {'MATCH' if audit_total == erp_total else 'MISMATCH'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
