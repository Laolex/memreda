"""Operator commands.

uv run --env-file ../.env python -m memreda.admin create-tenant --name "Synthetic Mart"
"""

from __future__ import annotations

import argparse

from memreda.core.clock import SystemClock
from memreda.core.config import Settings
from memreda.core.db import create_db_engine
from memreda.core.tenants import create_tenant
from memreda.seed import seed_demo


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create-tenant", help="create a tenant and print its id")
    create.add_argument("--name", required=True)
    sub.add_parser(
        "seed-demo",
        help="create the demonstration tenant with SYNTHETIC data (labelled, never live)",
    )
    args = parser.parse_args(argv)

    engine = create_db_engine(Settings())
    try:
        if args.command == "create-tenant":
            print(create_tenant(engine, args.name, SystemClock()))
        elif args.command == "seed-demo":
            settings = Settings()
            report = seed_demo(settings, engine, SystemClock())
            note = (
                "already present, nothing changed"
                if report.already_present
                else (f"created: {report.products} products, {report.batches} batches")
            )
            print(f"demonstration tenant {report.tenant_id} ({note})")
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
