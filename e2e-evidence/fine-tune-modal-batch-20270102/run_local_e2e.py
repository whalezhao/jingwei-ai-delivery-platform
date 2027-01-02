#!/usr/bin/env python3
"""人工调整两项修复的本地全栈 e2e（真 API + 真 Runner + 真 Gateway + 真前端仓库 + 后端系统）。

用法（在 api/ 下）：
    uv run python ../e2e-evidence/fine-tune-two-fixes-20270102/run_local_e2e.py --hold
说明：
- 前端仓库用本机真实仓库 fe-cisdigital-cap-audit-center 的裸仓（含 package.json dev 脚本与
  `prepare: pre-commit ...`，验证 --ignore-scripts 与关闭 pnpm 自动下载 packageManager 版本后能正常安装/启动）；
- 后端系统只配 preview_config.backend，用于验证「多系统需求不可预览系统被禁用」；
- 失败系统配 install_cmd 立刻失败，用于验证失败错误/日志落库并在 UI 显示而非永久 starting；
- GitLab 用内存 mock；其余真实执行。--hold 保持进程供 browser_check.mjs 做真浏览器验证与截图。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
API_DIR = ROOT / "api"
EVIDENCE_DIR = Path(__file__).resolve().parent
LOG_DIR = EVIDENCE_DIR / "logs"
sys.path.insert(0, str(API_DIR))

HOLD = "--hold" in sys.argv
API_PORT = 18220
WEB_PORT = 5175
REAL_FE_REPO = Path("/Users/han/pansoft/fe-cisdigital-cap-audit-center")
RUNTIME_PATH = Path("/tmp/vega-ft-annotation-runtime.json")

TMP = Path(tempfile.mkdtemp(prefix="vega-ft-two-e2e-"))
os.environ.update(
    {
        "VEGA_DATABASE_URL": f"sqlite+aiosqlite:///{TMP}/e2e.db",
        "VEGA_SECRET_KEY": "e2e-secret-key",
        "VEGA_DISABLE_SCHEDULER": "1",
        "VEGA_ADMIN_USERNAME": "admin",
        "VEGA_ADMIN_PASSWORD": "adminpw",
        "VEGA_API_URL": f"http://127.0.0.1:{API_PORT}",
        "VEGA_RUNNER_HOME": f"{TMP}/runner-home",
        "VEGA_WORKSPACE_HOME": f"{TMP}/workspace-home",
        "VEGA_PREVIEW_PORT_START": "18100",
        "VEGA_PREVIEW_PORT_END": "18199",
        "VEGA_PREVIEW_GATEWAY_POLL_S": "0.3",
        "VEGA_PREVIEW_GATEWAY_HOST": "127.0.0.1",
        "VEGA_PREVIEW_RUNNER_HOST": "127.0.0.1",
        "VEGA_PREVIEW_PUBLIC_HOST": "127.0.0.1",
        "VEGA_PREVIEW_WEB_ORIGIN": f"http://127.0.0.1:{WEB_PORT}",
        "VEGA_PLAN_CRG_HTTP": "0",
        "VEGA_PLAN_STRICT_MCP": "0",
        "VEGA_EGM_AUTO_REVIEW": "0",
        "VEGA_EGM_AUTO_DRIFT": "0",
        "VEGA_OCTO_API_URL": "",
        "VEGA_OCTO_BOT_TOKEN": "",
    }
)
os.environ.pop("NO_PROXY", None)
os.environ.pop("no_proxy", None)

import httpx  # noqa: E402
import uvicorn  # noqa: E402

from vega.auth import bootstrap_admin, hash_password  # noqa: E402
from vega.config import get_settings  # noqa: E402
from vega.crypto import encrypt  # noqa: E402
from vega.db import init_db, sessionmaker  # noqa: E402
from vega.gitlab import GitlabClient  # noqa: E402

LOG_LINES: list[str] = []


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    LOG_LINES.append(line)
    print(line, flush=True)


class MockGitlab:
    def __init__(self) -> None:
        self.mrs: dict[int, dict] = {}
        self.branches: dict[tuple[int, str], str] = {}

    def set_mr(self, iid: int, **fields) -> None:
        mr = {
            "iid": iid,
            "state": "opened",
            "title": f"MR !{iid}",
            "labels": ["ai-gen"],
            "target_branch": "nightly",
            "source_branch": "feature/dev",
            "sha": f"sha-{iid}",
            "web_url": f"http://gitlab.e2e/team/repo/-/merge_requests/{iid}",
        }
        mr.update(fields)
        self.mrs[iid] = mr

    def install(self) -> None:
        mock = self

        async def mr_detail(self, client, project_id, mr_iid):
            if mr_iid not in mock.mrs:
                raise httpx.HTTPStatusError(
                    "404", request=httpx.Request("GET", "http://x"), response=httpx.Response(404)
                )
            return dict(mock.mrs[mr_iid])

        async def update_mr(self, client, project_id, mr_iid, *, title=None, labels=None, target_branch=None, description=None):
            mr = mock.mrs[mr_iid]
            if title is not None:
                mr["title"] = title
            if labels is not None:
                mr["labels"] = [x.strip() for x in labels.split(",") if x.strip()]
            if target_branch is not None:
                mr["target_branch"] = target_branch
            return dict(mr)

        async def find_open_mr(self, client, project_id, *, source_branch):
            for mr in mock.mrs.values():
                if mr.get("state") == "opened" and mr.get("source_branch") == source_branch:
                    return dict(mr)
            return None

        async def create_mr(self, client, project_id, *, source, target, title, description, assignee_usernames, labels="ai-gen"):
            raise AssertionError("e2e 不应新建 MR")

        async def branch_exists(self, client, project_id, branch):
            return (project_id, branch) in mock.branches

        async def branch_head_sha(self, client, project_id, ref):
            return mock.branches.get((project_id, ref))

        GitlabClient.mr_detail = mr_detail  # type: ignore[method-assign]
        GitlabClient.update_mr = update_mr  # type: ignore[method-assign]
        GitlabClient.find_open_mr = find_open_mr  # type: ignore[method-assign]
        GitlabClient.create_mr = create_mr  # type: ignore[method-assign]
        GitlabClient.branch_exists = branch_exists  # type: ignore[method-assign]
        GitlabClient.branch_head_sha = branch_head_sha  # type: ignore[method-assign]


def _git(*args: str, cwd: Path | None = None) -> str:
    r = subprocess.run(["git", *args], cwd=str(cwd) if cwd else None, capture_output=True, text=True, check=True)
    return r.stdout.strip()


def _commit_file(work: Path, name: str, content: str, msg: str, branch: str) -> str:
    _git("checkout", "-qb", branch, cwd=work)
    (work / name).write_text(content, encoding="utf-8")
    _git("add", "-A", cwd=work)
    _git("-c", "user.name=seed", "-c", "user.email=seed@e2e", "commit", "-qm", msg, cwd=work)
    return _git("rev-parse", "HEAD", cwd=work)


def _make_bare_repos() -> dict:
    """真实前端裸仓 + 后端裸仓 + 失败演示裸仓（均在 TMP/gitroot/team 下，file:// 协议）。"""
    gitroot = TMP / "gitroot"
    team = gitroot / "team"
    team.mkdir(parents=True, exist_ok=True)

    # 1) 真实前端仓库：克隆本机 fe-cisdigital-cap-audit-center（保留 .npmrc / prepare 脚本 / vite 配置）
    fe_bare = team / "fe-audit.git"
    _git("clone", "-q", "--bare", str(REAL_FE_REPO), str(fe_bare))
    fe_default = _git("--git-dir", str(fe_bare), "symbolic-ref", "--short", "HEAD")
    fe_work = TMP / "seed-fe"
    _git("clone", "-q", str(fe_bare), str(fe_work))
    _git("checkout", "-qb", "feature/dev", cwd=fe_work)
    (fe_work / "E2E_DEV.txt").write_text("dev result\n", encoding="utf-8")
    router = fe_work / "src/router/index.ts"
    route_src = router.read_text(encoding="utf-8")
    assert "  ],\n});" in route_src, "router tail not found"
    route_src = route_src.replace(
        "  ],\n});",
        """    {
      path: '/report',
      name: 'Report',
      component: () => import('../views/e2e-report/index.vue'),
    },
  ],
});""",
        1,
    )
    router.write_text(route_src, encoding="utf-8")
    view_dir = fe_work / "src/views/e2e-report"
    view_dir.mkdir(parents=True, exist_ok=True)
    (view_dir / "index.vue").write_text(
        """<script setup lang="ts">
const rows = [
  { id: 1, name: '月度审计报表', owner: '张三' },
  { id: 2, name: '季度审计报表', owner: '李四' },
];
</script>

<template>
  <div class="e2e-report-page" style="padding: 24px">
    <h1>报表管理</h1>
    <button type="button" class="report-create-btn">新建报表</button>
    <table>
      <thead>
        <tr><th>报表名称</th><th>负责人</th></tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="row.id"><td>{{ row.name }}</td><td>{{ row.owner }}</td></tr>
      </tbody>
    </table>
  </div>
</template>
""",
        encoding="utf-8",
    )
    _git("add", "-A", cwd=fe_work)
    _git("-c", "user.name=seed", "-c", "user.email=seed@e2e", "commit", "--no-verify", "-qm", "feat: dev result + e2e report route", cwd=fe_work)
    fe_sha = _git("rev-parse", "HEAD", cwd=fe_work)
    _git("push", "-q", "origin", "feature/dev", cwd=fe_work)

    # 2) 后端仓库（Java 风格目录）
    be_root = team / "be-audit.git"
    be_work = TMP / "seed-be"
    be_work.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", "-b", "nightly", str(be_work))
    (be_work / "pom.xml").write_text("<project><artifactId>app-audit-center</artifactId></project>\n", encoding="utf-8")
    _git("add", "-A", cwd=be_work)
    _git("-c", "user.name=seed", "-c", "user.email=seed@e2e", "commit", "-qm", "init: backend", cwd=be_work)
    _git("checkout", "-qb", "feature/be", cwd=be_work)
    (be_work / "BE_FEATURE.txt").write_text("be dev\n", encoding="utf-8")
    _git("add", "-A", cwd=be_work)
    _git("-c", "user.name=seed", "-c", "user.email=seed@e2e", "commit", "-qm", "feat: be dev", cwd=be_work)
    _git("checkout", "-q", "nightly", cwd=be_work)
    _git("clone", "-q", "--bare", str(be_work), str(be_root))

    # 3) 失败演示仓库（前端配置 install_cmd 立刻失败）
    fail_root = team / "fail-demo.git"
    fail_work = TMP / "seed-fail"
    fail_work.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", "-b", "nightly", str(fail_work))
    (fail_work / "package.json").write_text(
        json.dumps({"name": "fail-demo", "scripts": {"dev": "node server.js"}}), encoding="utf-8"
    )
    (fail_work / "server.js").write_text("require('http').createServer((q,s)=>s.end('ok')).listen(process.env.PORT||18760)\n")
    _git("add", "-A", cwd=fail_work)
    _git("-c", "user.name=seed", "-c", "user.email=seed@e2e", "commit", "-qm", "init: fail demo", cwd=fail_work)
    _git("checkout", "-qb", "feature/fail", cwd=fail_work)
    (fail_work / "FAIL_FEATURE.txt").write_text("fail dev\n", encoding="utf-8")
    _git("add", "-A", cwd=fail_work)
    _git("-c", "user.name=seed", "-c", "user.email=seed@e2e", "commit", "-qm", "feat: fail dev", cwd=fail_work)
    _git("checkout", "-q", "nightly", cwd=fail_work)
    _git("clone", "-q", "--bare", str(fail_work), str(fail_root))

    return {
        "gitroot": gitroot,
        "fe_default": fe_default,
        "fe_sha": fe_sha,
    }


async def seed_db(repo_info: dict) -> dict:
    from vega.models import DevGroup, DevTask, Person, Requirement, RequirementSystem, System, SystemOwner

    await init_db()
    async with sessionmaker()() as db:
        await bootstrap_admin(db)
        person = Person(
            name="张三",
            username="zhangsan",
            gitlab_username="zhangsan",
            password_hash=hash_password("pw"),
            roles=["product", "dev"],
        )
        db.add(person)
        await db.flush()
        group = DevGroup(
            name="e2e-group",
            gitlab_base_url=f"file://{repo_info['gitroot']}",
            gitlab_token_enc=encrypt(get_settings().secret_key, "dummy-token"),
            webhook_secret="e2e-wh",
        )
        db.add(group)
        await db.flush()

        fe = System(
            group_id=group.id,
            gitlab_project_id=11,
            path="team/fe-audit",
            name="fe-cisdigital-cap-audit-center",
            code_prefix="FT",
            default_branch=repo_info["fe_default"],
            mr_target_branch=repo_info["fe_default"],
            # 留空 preview_config：走真实仓库自动识别（package.json dev: vite --mode dev）
            preview_config=None,
        )
        db.add(fe)
        await db.flush()
        be = System(
            group_id=group.id,
            gitlab_project_id=36,
            path="team/be-audit",
            name="app-cisdigital-cap-audit-center",
            code_prefix="FT",
            default_branch="nightly",
            mr_target_branch="nightly",
            preview_config={"backend": {"cmd": "java -jar app.jar", "port": 8080, "health_path": "/"}},
        )
        db.add(be)
        await db.flush()
        fail_sys = System(
            group_id=group.id,
            gitlab_project_id=37,
            path="team/fail-demo",
            name="fail-demo-sys",
            code_prefix="FT",
            default_branch="nightly",
            mr_target_branch="nightly",
            preview_config={
                "frontend": {
                    "cmd": "node server.js",
                    "port": 18760,
                    "health_path": "/",
                    "start_timeout_s": 5,
                    "install_cmd": (
                        "python3 -c \"import sys; print('INSTALL_BOOM_FOR_E2E: fake registry 403'); sys.exit(3)\""
                    ),
                }
            },
        )
        db.add(fail_sys)
        await db.flush()
        for s in (fe, be, fail_sys):
            db.add(SystemOwner(system_id=s.id, person_id=person.id))

        req = Requirement(
            system_id=fe.id,
            code="REQ-FE_CISDIGITA-2612-006",
            title="审计中心报表管理功能开发 1224",
            status="claimed",
            claimant_id=person.id,
        )
        db.add(req)
        await db.flush()
        db.add(RequirementSystem(requirement_id=req.id, system_id=be.id))
        db.add(
            DevTask(
                requirement_id=req.id,
                system_id=fe.id,
                code="TASK-REQ-FE_CISDIGITA-2612-006-1",
                title="前端开发任务",
                status="mr_created",
                creator_id=person.id,
                branch="feature/dev",
                mr_iid=501,
                mr_url="http://gitlab.e2e/team/fe-audit/-/merge_requests/501",
            )
        )
        db.add(
            DevTask(
                requirement_id=req.id,
                system_id=be.id,
                code="TASK-REQ-FE_CISDIGITA-2612-006-2",
                title="后端开发任务",
                status="mr_created",
                creator_id=person.id,
                branch="feature/be",
                mr_iid=502,
                mr_url="http://gitlab.e2e/team/be-audit/-/merge_requests/502",
            )
        )

        req_fail = Requirement(
            system_id=fail_sys.id,
            code="REQ-FT-FAIL-001",
            title="预览失败展示验证",
            status="claimed",
            claimant_id=person.id,
        )
        db.add(req_fail)
        await db.flush()
        db.add(
            DevTask(
                requirement_id=req_fail.id,
                system_id=fail_sys.id,
                code="TASK-REQ-FT-FAIL-001-1",
                title="失败演示开发任务",
                status="mr_created",
                creator_id=person.id,
                branch="feature/fail",
                mr_iid=503,
                mr_url="http://gitlab.e2e/team/fail-demo/-/merge_requests/503",
            )
        )
        await db.commit()
        return {
            "person_id": person.id,
            "fe_id": fe.id,
            "be_id": be.id,
            "fail_sys_id": fail_sys.id,
            "req_id": req.id,
            "req_fail_id": req_fail.id,
        }


async def start_api(app) -> tuple[uvicorn.Server, str]:
    config = uvicorn.Config(app, host="127.0.0.1", port=API_PORT, log_level="warning")
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    asyncio.create_task(server.serve())
    for _ in range(100):
        if server.started:
            break
        await asyncio.sleep(0.05)
    return server, f"http://127.0.0.1:{API_PORT}"


async def main() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log(f"tmp dir: {TMP}")
    mock = MockGitlab()
    mock.install()
    mock.set_mr(501, title="feat: 原开发结果", labels=["ai-gen"], target_branch="nightly", source_branch="feature/dev", sha="devhead-fe")
    mock.set_mr(502, target_branch="nightly", source_branch="feature/be", sha="devhead-be")
    mock.set_mr(503, target_branch="nightly", source_branch="feature/fail", sha="devhead-fail")
    repo_info = _make_bare_repos()
    seeded = await seed_db(repo_info)

    from vega.main import app
    from vega.preview_gateway import PreviewGatewayManager
    from vega.runner import Runner

    api_srv, base = await start_api(app)
    gw = PreviewGatewayManager(poll_s=0.3, host="127.0.0.1")
    gw_task = asyncio.create_task(gw.run())

    async with httpx.AsyncClient(base_url=base, timeout=60) as admin:
        r = await admin.post("/api/auth/login", json={"username": "admin", "password": "adminpw"})
        assert r.status_code == 200, r.text
        admin.headers["Authorization"] = f"Bearer {r.json()['token']}"
        node = (await admin.post("/api/runner-nodes", json={"name": "e2e-runner"})).json()
        node_token = node["token"]
        async with httpx.AsyncClient(base_url=base, headers={"Authorization": f"Bearer {node_token}"}) as rc:
            r = await rc.post("/api/runner/heartbeat")
            assert r.status_code == 200, r.text

    async with httpx.AsyncClient(base_url=base, timeout=60) as c:
        r = await c.post("/api/auth/login", json={"username": "zhangsan", "password": "pw"})
        assert r.status_code == 200, r.text
        token = r.json()["token"]
        c.headers["Authorization"] = f"Bearer {token}"

        # 预建线程（多系统：前端 + 后端；失败演示需求单系统）
        r = await c.post(
            f"/api/requirements/{seeded['req_id']}/fine-tune/threads",
            json={"system_ids": [seeded["fe_id"], seeded["be_id"]]},
        )
        assert r.status_code == 200, r.text
        tid = r.json()["id"]
        detail = (
            await c.get(f"/api/requirements/{seeded['req_id']}/fine-tune/threads/{tid}")
        ).json()
        by_sys = {b["system_id"]: b for b in detail["branches"]}
        assert by_sys[seeded["fe_id"]]["previewable"] is True
        assert by_sys[seeded["be_id"]]["previewable"] is False
        log(
            f"seeded multi-system thread={tid} fe.previewable={by_sys[seeded['fe_id']]['previewable']} "
            f"be.previewable={by_sys[seeded['be_id']]['previewable']} reason={by_sys[seeded['be_id']]['preview_unavailable_reason']!r}"
        )

        r = await c.post(f"/api/requirements/{seeded['req_fail_id']}/fine-tune/threads", json={})
        assert r.status_code == 200, r.text
        tid_fail = r.json()["id"]

        runner = Runner(workdir=TMP / "runner-home")
        runner.client = httpx.AsyncClient(
            base_url=base,
            headers={"Authorization": f"Bearer {node_token}"},
            timeout=60,
        )
        rc_client = httpx.AsyncClient(
            base_url=base,
            headers={"Authorization": f"Bearer {node_token}"},
            timeout=60,
        )
        stop = asyncio.Event()

        async def runner_loop() -> None:
            while not stop.is_set():
                try:
                    r = await rc_client.get("/api/runner/next", params={"wait": 0.5})
                    task = r.json().get("task")
                    if task:
                        log(f"runner claimed task id={task['id']} type={task['type']}")
                        if task["type"] == "fine_tune_turn":
                            payload = task.get("payload") or {}
                            prompt = payload.get("prompt") or ""
                            (LOG_DIR / "fine-tune-prompt.txt").write_text(prompt, encoding="utf-8")
                            (LOG_DIR / f"fine-tune-task-{task['id']}.json").write_text(
                                json.dumps(task, ensure_ascii=False, indent=2), encoding="utf-8"
                            )
                            log(f"captured fine_tune_turn prompt task={task['id']} chars={len(prompt)}")
                            rr = await rc_client.post(
                                f"/api/runner/tasks/{task['id']}/result",
                                json={
                                    "status": "done",
                                    "error": None,
                                    "data": {
                                        "status": "no_change",
                                        "branch": payload.get("branch") or "",
                                        "start_sha": "",
                                        "changed_files": [],
                                        "text": "e2e runner stub: prompt captured",
                                        "test_summary": None,
                                    },
                                },
                            )
                            log(f"fine_tune_turn stub result task={task['id']} -> HTTP {rr.status_code}")
                            continue
                        await runner.execute(task)
                    else:
                        await asyncio.sleep(0.1)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    log(f"runner loop error: {e}")
                    await asyncio.sleep(0.5)

        async def heartbeat_loop() -> None:
            while not stop.is_set():
                with contextlib.suppress(Exception):
                    await rc_client.post("/api/runner/heartbeat")
                try:
                    await asyncio.wait_for(stop.wait(), timeout=15)
                except asyncio.TimeoutError:
                    pass

        loop_task = asyncio.create_task(runner_loop())
        hb_task = asyncio.create_task(heartbeat_loop())

        runtime = {
            "api_base": base,
            "web_base": f"http://127.0.0.1:{WEB_PORT}",
            "token": token,
            "person_id": seeded["person_id"],
            "req_id": seeded["req_id"],
            "req_fail_id": seeded["req_fail_id"],
            "thread_id": tid,
            "thread_fail_id": tid_fail,
            "fe_system_id": seeded["fe_id"],
            "be_system_id": seeded["be_id"],
            "tmp_dir": str(TMP),
        }
        RUNTIME_PATH.write_text(json.dumps(runtime, ensure_ascii=False, indent=2), encoding="utf-8")
        log(f"stack ready; runtime={RUNTIME_PATH}; waiting for browser e2e...")

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, stop.set)
        await stop.wait()
        stop.set()
        for t in (loop_task, hb_task):
            t.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        with contextlib.suppress(Exception):
            await runner.stop_previews()
        with contextlib.suppress(Exception):
            await runner.client.aclose()
        with contextlib.suppress(Exception):
            await rc_client.aclose()

    (LOG_DIR / "stack.log").write_text("\n".join(LOG_LINES) + "\n", encoding="utf-8")
    gw_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await gw_task
    api_srv.should_exit = True
    await asyncio.sleep(0.3)
    log("STACK STOPPED")


if __name__ == "__main__":
    asyncio.run(main())
