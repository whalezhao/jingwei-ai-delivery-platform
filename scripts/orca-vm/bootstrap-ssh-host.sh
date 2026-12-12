#!/usr/bin/env bash
set -euo pipefail

# One-time, idempotent toolchain install on the persistent SSH host.
# Run from the desktop: ./scripts/orca-vm/bootstrap-ssh-host.sh
# Installs Node 22, pnpm 10, uv (+ CPython 3.13), and Claude Code under
# ~/.local on the host. No sudo and no secrets. Git auth is the host's SSH key,
# not a copied token; see README.md.
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
state_file="$script_dir/ssh-host-state.json"

json_value() {
  node -e '
    const fs = require("fs");
    try {
      const d = JSON.parse(fs.readFileSync(process.argv[1], "utf8"));
      const v = d[process.argv[2]];
      if (v !== undefined && v !== null) process.stdout.write(String(v));
    } catch {}
  ' "$state_file" "$1"
}
env_value() {
  local v="${!1:-}"
  if [ -n "$v" ]; then printf '%s' "$v"; else json_value "$2"; fi
}

ssh_username="$(env_value SSH_USERNAME ssh_username)"; ssh_username="${ssh_username:-ai}"
host="$(env_value SSH_HOST host)"; host="${host:-192.168.254.246}"
ssh_port="$(env_value SSH_PORT ssh_port)"; ssh_port="${ssh_port:-22}"
identity_file="$(env_value SSH_IDENTITY_FILE identity_file)"; identity_file="${identity_file:-$HOME/.ssh/id_ed25519}"

ssh_opts=(-p "$ssh_port" -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10)
if [ -n "$identity_file" ]; then
  ssh_opts+=(-i "$identity_file" -o IdentitiesOnly=yes)
fi

echo "bootstrapping $ssh_username@$host:$ssh_port" >&2
ssh "${ssh_opts[@]}" "$ssh_username@$host" 'bash -s' <<'REMOTE'
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH"
mkdir -p "$HOME/.local/bin" "$HOME/.local/src"

arch="$(uname -m)"
case "$arch" in
  x86_64) node_arch=x64 ;;
  aarch64|arm64) node_arch=arm64 ;;
  *) echo "unsupported arch: $arch" >&2; exit 1 ;;
esac

# --- Node 22 ---
node_major="$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0)"
if [ "$node_major" -lt 22 ]; then
  tarball="$(curl -fsSL https://nodejs.org/dist/latest-v22.x/SHASUMS256.txt \
    | grep -oE "node-v22\.[0-9]+\.[0-9]+-linux-${node_arch}\.tar\.xz" | head -1)"
  [ -n "$tarball" ] || { echo "could not resolve Node 22 tarball" >&2; exit 1; }
  tmp="$(mktemp -d)"
  curl -fsSL "https://nodejs.org/dist/latest-v22.x/$tarball" -o "$tmp/node.tar.xz"
  tar -xJf "$tmp/node.tar.xz" -C "$HOME/.local/src"
  rm -rf "$HOME/.local/node-v22"
  mv "$HOME/.local/src/${tarball%.tar.xz}" "$HOME/.local/node-v22"
  rm -rf "$tmp"
  for b in node npm npx corepack; do
    ln -sf "$HOME/.local/node-v22/bin/$b" "$HOME/.local/bin/$b"
  done
fi

# --- pnpm 10 (matches CI) ---
if ! command -v pnpm >/dev/null 2>&1; then
  npm install -g pnpm@10 --no-audit --no-fund
  ln -sf "$(npm prefix -g)/bin/pnpm" "$HOME/.local/bin/pnpm"
fi

# --- uv + CPython 3.13 (qa requires >=3.13) ---
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
uv python install 3.13

# --- Claude Code (interactive login is a separate user step) ---
# Installed from npm: claude.ai/install.sh redirects to the marketing site on
# this network, while registry.npmjs.org is reachable.
if ! command -v claude >/dev/null 2>&1; then
  npm install -g @anthropic-ai/claude-code --no-audit --no-fund
  ln -sf "$(npm prefix -g)/bin/claude" "$HOME/.local/bin/claude"
fi

echo "--- installed ---"
for c in node npm pnpm uv claude; do
  printf '%-8s ' "$c"
  command -v "$c" || { echo "MISSING" >&2; exit 1; }
done
node -v
pnpm -v
uv --version
claude --version
REMOTE