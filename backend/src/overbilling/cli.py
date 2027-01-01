import argparse
import json
from decimal import Decimal
from pathlib import Path

import psycopg

from overbilling import db
from overbilling.evals import DEFAULT_CAP_USD
from overbilling.seed import seed
from overbilling.settings import Settings


def _seed(_: argparse.Namespace) -> None:
    settings = Settings()
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        db.apply_schema(conn)
        counts = seed(conn, settings.data_dir)
    print(", ".join(f"{name}: {count}" for name, count in counts.items()))


def _reset(_: argparse.Namespace) -> None:
    db.reset(Settings().database_url)
    print("Database schema recreated. Run `overbilling seed` to load the dataset.")


def _eval(args: argparse.Namespace) -> None:
    # imported here so that seeding does not load the pipeline
    from overbilling.evals import run
    from overbilling.evals.estimate import estimate

    if args.estimate:
        print(estimate(args.variant, args.split, limit=args.limit, use_cache=not args.no_cache))
        return
    report = run.evaluate(
        args.variant,
        args.split,
        limit=args.limit,
        max_cost_usd=args.max_cost_usd,
        use_cache=not args.no_cache,
    )
    path = run.write(report, args.out)
    print(run.summary(report))
    print(f"Report: {path}")


def _gate(args: argparse.Namespace) -> None:
    from overbilling.evals.gate import breaches

    thresholds = args.thresholds or Settings().evals_dir / "thresholds.yaml"
    report = json.loads(args.report.read_text())
    failed = breaches(report, thresholds.read_text())
    if report.get("dirty"):
        print(f"Note: the report is from commit {report['commit']} with uncommitted changes.")
    if failed:
        print("Gate failed:", *[f"  - {line}" for line in failed], sep="\n")
        raise SystemExit(1)
    print("Gate passed.")


def _demo_checks(args: argparse.Namespace) -> None:
    from overbilling.demo import check_some

    pool = db.open_pool(Settings().database_url)
    try:
        check_some(pool, args.limit)
    finally:
        pool.close()


def main() -> None:
    parser = argparse.ArgumentParser(prog="overbilling")
    commands = parser.add_subparsers(required=True)
    commands.add_parser("seed", help="load the dataset").set_defaults(run=_seed)
    commands.add_parser("reset", help="drop and recreate the schema").set_defaults(run=_reset)

    evaluation = commands.add_parser("eval", help="score a variant against the planted errors")
    evaluation.add_argument(
        "--variant", required=True, choices=["baseline", "single_prompt", "agent"]
    )
    evaluation.add_argument("--split", required=True, choices=["dev", "heldout"])
    evaluation.add_argument("--limit", type=int, help="only the first N invoices")
    evaluation.add_argument(
        "--max-cost-usd",
        type=Decimal,
        help=f"stop before spending more; default {DEFAULT_CAP_USD} with a paid provider",
    )
    evaluation.add_argument("--no-cache", action="store_true", help="do not reuse model answers")
    evaluation.add_argument(
        "--estimate", action="store_true", help="price a paid run without making it"
    )
    evaluation.add_argument("--out", type=Path, help="where to write the report")
    evaluation.set_defaults(run=_eval)

    gate = commands.add_parser("gate", help="fail a report that is below the thresholds")
    gate.add_argument("--report", required=True, type=Path)
    gate.add_argument("--thresholds", type=Path)
    gate.set_defaults(run=_gate)

    demo = commands.add_parser("demo-checks", help="check some invoices to fill the demo queue")
    demo.add_argument("--limit", required=True, type=int)
    demo.set_defaults(run=_demo_checks)
    args = parser.parse_args()
    try:
        args.run(args)
    except (ValueError, psycopg.OperationalError) as error:
        raise SystemExit(f"error: {error}") from None


if __name__ == "__main__":
    main()
