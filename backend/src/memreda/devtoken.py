"""Mint a development token (dev and test environments only).

    uv run --env-file ../.env python -m memreda.devtoken \\
        --sub alice@example.test --tenant <uuid> --role approver --ttl-minutes 60
"""

from __future__ import annotations

import argparse
import sys
from datetime import timedelta
from uuid import UUID

from memreda.core.auth import DEV_SCHEME, DevTokenClaims, issue_dev_token
from memreda.core.clock import SystemClock
from memreda.core.config import Settings
from memreda.core.identity import ActorKind, Role


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sub", required=True)
    parser.add_argument("--tenant", required=True, type=UUID)
    parser.add_argument("--kind", choices=[k.value for k in ActorKind], default="human")
    parser.add_argument("--role", action="append", choices=[r.value for r in Role], default=[])
    parser.add_argument("--ttl-minutes", type=int, default=60)
    args = parser.parse_args(argv)

    settings = Settings()
    if not settings.dev_auth_enabled or settings.env not in ("dev", "test"):
        print("dev auth is not enabled in this environment", file=sys.stderr)
        return 2
    assert settings.dev_auth_secret is not None  # noqa: S101 - guaranteed by Settings
    expires = SystemClock().now() + timedelta(minutes=args.ttl_minutes)
    claims = DevTokenClaims(
        sub=args.sub,
        tenant_id=args.tenant,
        kind=ActorKind(args.kind),
        roles=tuple(Role(r) for r in args.role),
        exp=int(expires.timestamp()),
    )
    token = issue_dev_token(settings.dev_auth_secret.get_secret_value(), claims)
    print(f"Authorization: {DEV_SCHEME} {token}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
