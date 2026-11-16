#!/bin/sh
# Create .env from .env.example with random local passwords. Never overwrites.
set -eu
cd "$(dirname "$0")/.."

if [ -e .env ]; then
  echo ".env already exists; not overwriting." >&2
  exit 0
fi

umask 077
python3 - <<'EOF'
import secrets
from pathlib import Path

lines = []
for line in Path(".env.example").read_text().splitlines():
    if line.endswith("=change-me"):
        line = line[: -len("change-me")] + secrets.token_urlsafe(24)
    lines.append(line)
Path(".env").write_text("\n".join(lines) + "\n")
EOF
echo "Created .env with random passwords (mode 600)."
