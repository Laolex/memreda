"""The demonstration deployment files keep their security promises (docs/deploy-demo.md)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from memreda.seed import DEMO_TENANT_ID

ROOT = Path(__file__).resolve().parents[3]
DEPLOY = ROOT / "deploy"


def test_the_env_script_pins_the_seeded_demonstration_tenant() -> None:
    script = (DEPLOY / "init-demo-env.sh").read_text()
    match = re.search(r"^tenant=([0-9a-f-]{36})$", script, re.MULTILINE)
    assert match is not None
    assert match.group(1) == str(DEMO_TENANT_ID)


def test_only_caddy_publishes_ports_and_development_auth_is_off() -> None:
    compose = (DEPLOY / "docker-compose.demo.yml").read_text()
    services = re.split(r"^  (?=[a-z]+:$)", compose.split("\nservices:\n", 1)[1], flags=re.M)
    by_name = {block.split(":", 1)[0]: block for block in services if block.strip()}
    assert set(by_name) >= {"postgres", "api", "web"}
    assert "ports:" not in by_name["postgres"]
    assert "ports:" not in by_name["api"]
    assert "ports:" in by_name["web"]
    assert 'MEMREDA_DEV_AUTH_ENABLED: "false"' in by_name["api"]
    assert 'MEMREDA_DEMO_ACCESS_ENABLED: "true"' in by_name["api"]
    assert "MEMREDA_ENV: prod" in by_name["api"]


def test_the_generated_secrets_file_is_never_committed() -> None:
    ignored = subprocess.run(
        ["git", "check-ignore", "-q", "deploy/.env.demo"], cwd=ROOT, check=False
    )
    assert ignored.returncode == 0
