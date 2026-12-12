# Orca per-workspace environment (SSH host)

Each Orca workspace runs on the persistent Linux host `192.168.254.246` as `ai`.
`orca.yaml` points its `vega-ssh` recipe at these scripts:

| File | Runs on | Purpose |
|---|---|---|
| `bootstrap-ssh-host.sh` | desktop, once | Installs Node 22, pnpm 10, uv + CPython 3.13, Claude Code under `~/.local` |
| `configure-host-llm.sh` | desktop, once | Points the host's Claude Code at the person's custom Anthropic-compatible endpoint |
| `vega-ssh-create.sh` | desktop | Clones/updates the primary checkout on the host and emits the SSH recipe result |
| `setup-workspace.sh` | host, per worktree | `uv sync` for api/qa, `pnpm install` for web, `npm ci` for the QA runner |

`ssh-host-state.json` holds only non-secret wiring (host, user, paths). Every value
can be overridden with the matching env var (`SSH_HOST`, `SSH_USERNAME`, `SSH_PORT`,
`SSH_IDENTITY_FILE`, `PROJECT_ROOT`, `REPO_URL`, `REPO_PUSH_URL`, `REPO_REF`,
`SSH_LABEL`).

## One-time host setup

```bash
./scripts/orca-vm/bootstrap-ssh-host.sh
ssh ai@192.168.254.246 'cat ~/.ssh/id_ed25519.pub'   # add at github.com/settings/keys
ssh ai@192.168.254.246 'ssh -T git@github.com'       # expect "Hi <user>!"
./scripts/orca-vm/configure-host-llm.sh
```

Fetch uses the HTTPS URL (it works on this network); push uses the host's own
SSH key (`git@github.com:whalezhao/jingwei-ai-delivery-platform.git`). The key
must be authorized on GitHub, or `git.push` fails in the doctor. `gh` is not
installed on the host: its release download stalls on the same network, and the
desktop's authenticated `gh` adds the key instead.

`configure-host-llm.sh` writes `~/.claude/settings.json` (mode 600) with the
person's `llm_base_url`, `llm_model`, and key from the vega database. The key is
piped straight to the host; it never passes through this repo or a commit.
Re-run the script to rotate the key.

## Per-workspace flow

1. Orca runs `vega-ssh-create.sh`, which fast-forwards `/home/ai/vega` to `main`
   and returns the SSH target.
2. Orca creates a linked worktree for the workspace and runs
   `setup-workspace.sh` there, installing that worktree's own `.venv` and
   `node_modules`.
3. Agents work in the worktree; the primary checkout stays clean.

## Checks

```bash
orca vm recipe doctor vega-ssh --repo-path /Users/han/github/vega --json
```

On the host, with the worktree path:

```bash
~/.orca-remote/runtimes/node-*/bin/node \
  ~/.orca-remote/orcad-*/out/cli/index.js \
  vm env doctor --path <worktree> --run-setup --json
```

## Notes

- Playwright browsers are not installed by setup (hundreds of MB per host). Run
  `npx playwright install chromium` on the host if QA browser runs are needed.
- `.env` is intentionally not copied; it holds secrets and is gitignored.
- The host's `/usr/bin/orca` is the GNOME screen reader, not Orca's CLI. Use the
  bundled `out/cli/index.js` shown above.