from __future__ import annotations
import argparse
from datetime import date
from pathlib import Path
from rev_intel.config import DEFAULT_DB_PATH
from rev_intel.generator import build_portfolio_db


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the deterministic hospitality SQLite warehouse.")
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--start-date", type=str, default="2026-04-01")
    parser.add_argument("--days", type=int, default=180)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    counts = build_portfolio_db(
        db_path=args.db_path,
        start_date=date.fromisoformat(args.start_date),
        days=args.days,
        seed=args.seed,
        overwrite=True,
    )
    print(f"Built {args.db_path} | counts={counts}")


if __name__ == "__main__":
    main()
