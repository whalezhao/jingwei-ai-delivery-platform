#!/usr/bin/env bash
set -euo pipefail

# Prints exactly one recipe-result JSON object on stdout; progress goes to stderr.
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
project_root="$(env_value PROJECT_ROOT project_root)"; project_root="${project_root:-/home/ai/vega}"
repo_url="$(env_value REPO_URL repo_url)"; repo_url="${repo_url:-https://github.com/whalezhao/jingwei-ai-delivery-platform.git}"
repo_push_url="$(env_value REPO_PUSH_URL repo_push_url)"; repo_push_url="${repo_push_url:-git@github.com:whalezhao/jingwei-ai-delivery-platform.git}"
repo_ref="$(env_value REPO_REF repo_ref)"; repo_ref="${repo_ref:-main}"
label="$(env_value SSH_LABEL label)"; label="${label:-vega-ssh-host}"
git_user_name="$(env_value GIT_USER_NAME git_user_name)"
git_user_email="$(env_value GIT_USER_EMAIL git_user_email)"

ssh_opts=(-p "$ssh_port" -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10)
if [ -n "$identity_file" ]; then
  ssh_opts+=(-i "$identity_file" -o IdentitiesOnly=yes)
fi

# Ensure the primary checkout exists at the base ref on the host. Orca creates a
# linked worktree per workspace from this checkout; agents never work here.
remote_sync='
set -euo pipefail
export GIT_TERMINAL_PROMPT=0
[ -d "$project_root/.git" ] || git clone "$repo_url" "$project_root"
cd "$project_root"
# Fetch stays on HTTPS (works here); pushes go over the host SSH key.
git remote set-url origin "$repo_url"
git remote set-url --push origin "$repo_push_url"
n=0
until git fetch origin "$repo_ref"; do
  n=$((n + 1))
  [ "$n" -lt 3 ] || { echo "git fetch failed after $n attempts" >&2; exit 1; }
  sleep 3
done
git checkout -B "$repo_ref" FETCH_HEAD
git config user.name "$git_user_name"
git config user.email "$git_user_email"
'
ssh "${ssh_opts[@]}" "$ssh_username@$host" "$(printf \
  'project_root=%q repo_url=%q repo_push_url=%q repo_ref=%q git_user_name=%q git_user_email=%q bash -lc %q' \
  "$project_root" "$repo_url" "$repo_push_url" "$repo_ref" "$git_user_name" "$git_user_email" "$remote_sync")" >&2

node -e '
  const [label, host, port, username, identityFile, root] = process.argv.slice(1);
  const target = {
    label,
    host,
    port: Number(port),
    username,
    identitiesOnly: true,
  };
  if (identityFile) target.identityFile = identityFile;
  console.log(JSON.stringify({
    schemaVersion: 1,
    connection: { type: "ssh", projectRoot: root, target },
  }));
' "$label" "$host" "$ssh_port" "$ssh_username" "$identity_file" "$project_root"