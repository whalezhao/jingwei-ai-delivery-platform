#!/usr/bin/env bash
set -euo pipefail

# Points Claude Code on the SSH host at the person's custom Anthropic-compatible
# endpoint instead of the official API. Reads that endpoint's key from the
# running vega-api container, pipes the generated settings straight to the
# host, and never prints or stores the key locally.
#
# Run from the desktop: ./scripts/orca-vm/configure-host-llm.sh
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

ssh_username="${SSH_USERNAME:-$(json_value ssh_username)}"; ssh_username="${ssh_username:-ai}"
host="${SSH_HOST:-$(json_value host)}"; host="${host:-192.168.254.246}"
ssh_port="${SSH_PORT:-$(json_value ssh_port)}"; ssh_port="${ssh_port:-22}"
identity_file="${SSH_IDENTITY_FILE:-$(json_value identity_file)}"; identity_file="${identity_file:-$HOME/.ssh/id_ed25519}"
container="${VEGA_API_CONTAINER:-vega-api-1}"
person="${VEGA_LLM_PERSON:-赵寒}"

ssh_opts=(-p "$ssh_port" -o BatchMode=yes -o StrictHostKeyChecking=yes)
if [ -n "$identity_file" ]; then
  ssh_opts+=(-i "$identity_file" -o IdentitiesOnly=yes)
fi

remote_script='
umask 077
mkdir -p ~/.claude
[ -f ~/.claude/settings.json ] && cp ~/.claude/settings.json ~/.claude/settings.json.bak
cat > ~/.claude/settings.json
chmod 600 ~/.claude/settings.json
~/.local/bin/claude auth status --json
'

docker exec -i "$container" python - "$person" <<'PY' | ssh "${ssh_opts[@]}" "$ssh_username@$host" "$remote_script"
import asyncio, json, os, sys

import asyncpg

sys.path.insert(0, "/app")
from vega.crypto import decrypt

person = sys.argv[1]


async def main():
    url = os.environ["VEGA_DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://")
    conn = await asyncpg.connect(url)
    row = await conn.fetchrow(
        "select llm_base_url, llm_model, llm_api_key_enc from person"
        " where name = $1 and coalesce(llm_base_url, '') <> ''",
        person,
    )
    await conn.close()
    if not row:
        raise SystemExit(f"no custom LLM configured for {person}")
    key = decrypt(os.environ["VEGA_SECRET_KEY"], row["llm_api_key_enc"])
    if not key:
        raise SystemExit("decrypted key is empty")
    base = row["llm_base_url"].rstrip("/")
    model = row["llm_model"]
    print(json.dumps({
        "env": {
            "ANTHROPIC_BASE_URL": base,
            "ANTHROPIC_API_KEY": key,
            "ANTHROPIC_AUTH_TOKEN": key,
            "ANTHROPIC_MODEL": model,
            "ANTHROPIC_SMALL_FAST_MODEL": model,
            "DISABLE_TELEMETRY": "1",
        }
    }, ensure_ascii=False, indent=2))


asyncio.run(main())
PY