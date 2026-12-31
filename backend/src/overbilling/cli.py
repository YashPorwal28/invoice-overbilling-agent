import argparse

import psycopg

from overbilling import db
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


def main() -> None:
    parser = argparse.ArgumentParser(prog="overbilling")
    commands = parser.add_subparsers(required=True)
    commands.add_parser("seed", help="load the dataset").set_defaults(run=_seed)
    commands.add_parser("reset", help="drop and recreate the schema").set_defaults(run=_reset)
    args = parser.parse_args()
    try:
        args.run(args)
    except (ValueError, psycopg.OperationalError) as error:
        raise SystemExit(f"error: {error}") from None


if __name__ == "__main__":
    main()
