# vega-api / vega-runner

## Overview

The Python deployment unit of the JINGWEI AI R&D Delivery Platform. One package (`vega`) ships two
entry points: the FastAPI service `vega.main:app` (vega-api) and the long-polling
runner `python -m vega.runner` (vega-runner). The root of this directory holds
only build manifests, container definitions and runner prompt/config; all
application code lives under [`./vega/README.md`](./vega/README.md).

## Interface

- Package metadata: `vega-api` 1.0.0, Python `>=3.12`, wheel packages `["vega"]` [`pyproject.toml:project`], [`pyproject.toml:tool.hatch.build.targets.wheel`].
- Runtime dependencies: FastAPI, uvicorn, async SQLAlchemy 2 (`aiosqlite` + `asyncpg`), httpx, APScheduler `<4`, cryptography, pydantic-settings, python-multipart [`pyproject.toml:dependencies`].
- Dev dependencies: pytest, pytest-asyncio, respx; pytest runs with `asyncio_mode="auto"`, `testpaths=["tests"]`, `pythonpath=["."]` [`pyproject.toml:dependency-groups.dev`], [`pyproject.toml:tool.pytest.ini_options`].
- API image: build target `api`, exposes port 8000, runs `uvicorn vega.main:app --timeout-graceful-shutdown 3` [`Dockerfile:FROM base AS api`], [`Dockerfile:CMD`].
- Runner image: build target `runner`, runs `python -m vega.runner`; baking git, node 24, JRE 25, claude-code 2.1.351, ast-grep, pyright, typescript-language-server, jdtls, code-review-graph, serena-agent, pre-commit, billion-context, rtk, and the vendored context-mode plugin [`Dockerfile:FROM base AS runner`], [`Dockerfile:CMD`].
- Runner global prompt: `runner-claude.md` is baked into the image at `/opt/runner-claude.md` and synced idempotently to `$CLAUDE_CONFIG_DIR/CLAUDE.md` on runner startup (the claude-config volume is not overwritten on image updates).
- Child contract: [`./vega/README.md`](./vega/README.md) — package layout, state machines and internal modules.
- Local dev env: `.env` is read by pydantic-settings from the working directory; currently only sets `VEGA_OCTO_API_URL` [`.env:VEGA_OCTO_API_URL`].
- Python/tooling config: `.python-version` = 3.12; `pyrightconfig.json` points at `.venv` with `extraPaths=["."]` [`.python-version`], [`pyrightconfig.json:venvPath`].

## Invariants

- `Dockerfile` must stay multi-stage with exactly the `api` and `runner` targets: compose selects them with `--target`; a bare `docker build` falls through to the last stage (`runner`) [`Dockerfile:1-2`].
- Both entry points ship from the same wheel (`packages = ["vega"]`); `vega.runner` is a module entry, not a declared console script [`pyproject.toml:tool.hatch.build.targets.wheel`], [`Dockerfile:CMD`].
- The runner's claude-code version is pinned in the image (2.1.351); changing it is an image rebuild, not a runtime setting [`Dockerfile:43`].
- `CLAUDE_CONFIG_DIR=/root/.claude-vega` and `IS_SANDBOX=1` are required for the runner's root/container sandbox model; the claude-config volume is seeded from the image only on first creation, so runtime assets (document-skills, `CLAUDE.md`) are synced on each runner startup instead of relying on image seeding.
- LSP plugins come only from the vendored marketplace `vega-plugins`; runtime `settings.json` `lspServers` are not honored [`Dockerfile:59-67`].
- Vendored EGM (`/opt/egm`) is intentionally not added to the marketplace and is loaded only via `--plugin-dir` for EGM tasks [`Dockerfile:68-70`].
- `.env`, `.venv`, tests, backups, `.claude`, caches and `*.db` are excluded from the image by `.dockerignore`; secrets/config must therefore come from the runtime environment [`.dockerignore`].
- Dependencies are locked by `uv.lock` and installed with `uv sync --frozen --no-dev` in the image [`uv.lock`], [`Dockerfile:14-17`].

## Side Effects

- Container build reaches the network for PyPI (`PIP_INDEX_URL`), npm (`NPM_REGISTRY`), apt (`APT_MIRROR`), the jdtls snapshot (`JDTLS_URL`) and rtk releases (`RTK_BASE_URL`); these are build args, not runtime config [`Dockerfile:5`], [`Dockerfile:26-28`].
- Database drivers `aiosqlite` and `asyncpg` are both bundled, so one image can target SQLite or PostgreSQL [`pyproject.toml:dependencies`].
- The `runner` stage runs as root with `IS_SANDBOX=1` and `CLAUDE_CONFIG_DIR=/root/.claude-vega`, executing `python -m vega.runner` [`Dockerfile:54-58`], [`Dockerfile:CMD`].
- `.env` is a local-only file: it is git-ignored and docker-ignored, so it never ships [`.gitignore:*.env`], [`.dockerignore`].

## Verification

- Run: `cd api && uv sync && uv run pytest -q`
- Single file: `uv run pytest tests/test_queue.py -q`
- Container: `docker build --target api .` and `docker build --target runner .` (bare `docker build` lands on `runner`).
