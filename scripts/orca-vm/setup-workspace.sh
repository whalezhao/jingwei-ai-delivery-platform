#!/usr/bin/env bash
set -euo pipefail

# Runs inside a fresh worktree on the SSH host, from orca.yaml scripts.setup.
export PATH="$HOME/.local/bin:$PATH"

root="$(git rev-parse --show-toplevel)"
cd "$root"

missing=""
for c in uv node pnpm npm; do
  command -v "$c" >/dev/null 2>&1 || missing="$missing $c"
done
if [ -n "$missing" ]; then
  echo "missing tools:$missing" >&2
  echo "run scripts/orca-vm/bootstrap-ssh-host.sh from the desktop once" >&2
  exit 1
fi

# Each worktree owns its .venv and node_modules, so installs are isolated.
(cd api && uv sync --frozen)
(cd qa && uv sync --frozen)
(cd web && pnpm install --frozen-lockfile)
(cd qa/runner && npm ci --no-audit --no-fund)

echo "setup complete: $(basename "$root")"