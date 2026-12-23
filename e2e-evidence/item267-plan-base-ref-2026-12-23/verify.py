"""item 267 本地 e2e：真实 git + 真实 code-review-graph CLI 验证方案轮按 base_ref 检出基线与图一致。

运行：cd api && uv run python ../e2e-evidence/item267-plan-base-ref-2026-12-23/verify.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "api"))
TMP = Path(tempfile.mkdtemp(prefix="vega-item267-e2e-"))
os.environ.update(
    {
        "VEGA_DATABASE_URL": f"sqlite+aiosqlite:///{TMP}/e2e.db",
        "VEGA_SECRET_KEY": "e2e-not-a-secret-value",
        "VEGA_DISABLE_SCHEDULER": "1",
        "VEGA_API_URL": "http://api.test",
        "VEGA_PLAN_CRG_HTTP": "0",
    }
)
os.environ.pop("NO_PROXY", None)
os.environ.pop("no_proxy", None)

from vega.runner import Runner  # noqa: E402

GIT = ["git", "-c", "user.name=e2e", "-c", "user.email=e2e@test"]


def rev(cwd: Path | str, ref: str) -> str:
    r = subprocess.run(["git", "rev-parse", ref], cwd=str(cwd), capture_output=True, text=True, check=True)
    return r.stdout.strip()


def bare_rev(bare: Path, ref: str) -> str:
    r = subprocess.run(
        ["git", "--git-dir", str(bare), "rev-parse", ref], capture_output=True, text=True, check=True
    )
    return r.stdout.strip()


def commit(seed: Path, message: str) -> str:
    subprocess.run([*GIT, "add", "-A"], cwd=seed, check=True)
    subprocess.run([*GIT, "commit", "-qm", message], cwd=seed, check=True)
    return rev(seed, "HEAD")


def make_repo(root: Path, name: str, *, branch: str | None = None, tag: str | None = None) -> dict:
    seed = root / f"seed-{name}"
    seed.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "master", str(seed)], check=True)
    (seed / "README.md").write_text(f"# {name}\nmaster\n", encoding="utf-8")
    (seed / "mod.py").write_text('def version():\n    return "master"\n', encoding="utf-8")
    master = commit(seed, "master")
    target_branch = branch or tag
    target = None
    if target_branch:
        subprocess.run(["git", "checkout", "-qb", target_branch], cwd=seed, check=True)
        content = branch or tag
        (seed / "README.md").write_text(f"# {name}\n{content}\n", encoding="utf-8")
        (seed / "mod.py").write_text(f'def version():\n    return "{content}"\n', encoding="utf-8")
        target = commit(seed, content)
        if tag:
            subprocess.run(["git", "tag", tag], cwd=seed, check=True)
        subprocess.run(["git", "checkout", "-q", "master"], cwd=seed, check=True)
    bare = root / f"{name}.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(bare)], check=True)
    assert bare_rev(bare, "HEAD") == master
    return {
        "name": name,
        "seed": seed,
        "bare": bare,
        "url": f"file://{bare}",
        "master": master,
        "target": target,
        "base_ref": branch or tag,
        "content": branch or tag,
    }


def crg_status(repo: Path) -> dict:
    r = subprocess.run(
        ["code-review-graph", "status", "--repo", str(repo), "--json"],
        capture_output=True, text=True, check=True,
    )
    return json.loads(r.stdout)


def graph_meta(repo: Path, key: str) -> str:
    db = repo / ".code-review-graph" / "graph.db"
    with sqlite3.connect(db) as conn:
        row = conn.execute("SELECT value FROM metadata WHERE key = ?", (key,)).fetchone()
    return row[0] if row else ""


async def main() -> None:
    root = TMP / "repos"
    root.mkdir()
    # 两个仓、两种 base_ref：分支 + tag；两个仓的默认分支都是 master 且内容不同
    app = make_repo(root, "app-a", branch="dev-base")
    srch = make_repo(root, "srch", tag="release/2.0")
    runner = Runner(workdir=TMP / "home")
    runner._crg_sync_bg = lambda repo: None  # 本轮显式同步 CRG，避免后台顺带 embed
    runner._daemon_register = lambda repo: None
    payload = {
        "requirement_id": 31,
        "session_id": "sid",
        "resume": False,
        "prompt": "入口在哪",
        "mode": "requirement",
        "docs": [],
        "claude_env": {},
        "git_http_url": app["url"],
        "git_token": "",
        "default_branch": "master",
        "repos": [
            {
                "system_id": 1, "name": app["name"], "path": "team/app-a", "role": "primary",
                "git_http_url": app["url"], "default_branch": "master", "base_ref": app["base_ref"],
            },
            {
                "system_id": 2, "name": srch["name"], "path": "team/srch", "role": "related",
                "git_http_url": srch["url"], "default_branch": "master", "base_ref": srch["base_ref"],
            },
        ],
    }

    prepared = await runner._prepare_repos(payload)
    print("== prepared baselines ==")
    assert all(p["error"] == "" for p in prepared), prepared
    assert {p["name"] for p in prepared} == {"app-a", "srch"}
    by_name = {p["name"]: p for p in prepared}
    for repo, p in ((app, by_name["app-a"]), (srch, by_name["srch"])):
        baseline = Path(p["repo"])
        shared = runner._repo_dir(repo["url"])
        head = rev(baseline, "HEAD")
        readme = (baseline / "README.md").read_text(encoding="utf-8")
        mod_version = subprocess.run(
            [sys.executable, "-B", "-c", f"import sys; sys.path.insert(0, {str(baseline)!r}); import mod; print(mod.version())"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        print(f"[{repo['name']}] base_ref={repo['base_ref']} baseline={baseline} head={head}")
        print(f"  shared={shared} shared_HEAD={rev(shared, 'HEAD')} shared_README={((shared / 'README.md').read_text(encoding='utf-8')).splitlines()[-1]}")
        print(f"  README={readme.splitlines()[-1]!r} mod.version()={mod_version!r}")
        assert baseline != shared
        assert head == repo["target"], (head, repo["target"])
        assert readme == f"# {repo['name']}\n{repo['content']}\n"
        assert mod_version == repo["content"]
        assert rev(shared, "HEAD") == repo["master"]

        runner._crg_sync(baseline)  # 真实 code-review-graph build --repo baseline
        st = crg_status(baseline)
        root_meta = Path(graph_meta(baseline, "repo_root")).resolve()
        head_meta = graph_meta(baseline, "git_head_sha")
        porcelain = subprocess.run(
            ["git", "status", "--porcelain"], cwd=baseline, capture_output=True, text=True, check=True
        ).stdout.strip()
        print(f"  CRG built_at_commit={st['built_at_commit']} current_sha={st['current_sha']} build_incomplete={st['build_incomplete']}")
        print(f"  CRG graph metadata repo_root={root_meta} git_head_sha={head_meta}")
        print(f"  git status --porcelain={porcelain!r}")
        assert st["built_at_commit"] == st["current_sha"] == head
        assert not st["build_incomplete"]
        assert root_meta == baseline.resolve()
        assert head_meta == head
        assert porcelain == ""
        runner._assert_baseline_clean(str(baseline))
        await runner._crg_ready(baseline, timeout=30)

    prompt = runner._with_repos("入口在哪", prepared)
    print("== prompt repo lines ==")
    for line in prompt.splitlines():
        if line.startswith("- team/") or "repo_root" in line:
            print(line)
    assert str(by_name["app-a"]["repo"]) in prompt and str(by_name["srch"]["repo"]) in prompt

    # 分支 base_ref 前进：同目录强制检出到新 sha，CRG 图增量更新到新 commit
    print("== branch base_ref moves ==")
    seed = app["seed"]
    subprocess.run(["git", "checkout", "-q", "dev-base"], cwd=seed, check=True)
    (seed / "README.md").write_text("# app-a\ndev-base-v2\n", encoding="utf-8")
    (seed / "mod.py").write_text('def version():\n    return "dev-base-v2"\n', encoding="utf-8")
    new_sha = commit(seed, "dev-base-v2")
    subprocess.run(["git", "push", "-q", str(app["bare"]), "dev-base"], cwd=seed, check=True)
    runner._repo_synced[app["url"]] = time.monotonic() - 3600
    prepared2 = await runner._prepare_repos(payload)
    p2 = next(p for p in prepared2 if p["name"] == "app-a")
    baseline2 = Path(p2["repo"])
    assert baseline2 == Path(by_name["app-a"]["repo"])
    assert rev(baseline2, "HEAD") == new_sha
    assert (baseline2 / "README.md").read_text(encoding="utf-8") == "# app-a\ndev-base-v2\n"
    runner._crg_sync(baseline2)
    st2 = crg_status(baseline2)
    print(f"[app-a] new_head={new_sha} built_at_commit={st2['built_at_commit']} current_sha={st2['current_sha']} repo_root={Path(graph_meta(baseline2, 'repo_root')).resolve()}")
    assert st2["built_at_commit"] == st2["current_sha"] == new_sha
    assert graph_meta(baseline2, "git_head_sha") == new_sha
    print("== ALL ASSERTIONS PASSED ==")


if __name__ == "__main__":
    asyncio.run(main())
