#!/usr/bin/env python3
"""微调 P0+P1 本地真实 e2e：真 API 进程 + 真 Runner（claude stub）+ 真 git 裸仓 + 真 devserver/后端预览 +
真 Preview Gateway（18100 端口段、token→cookie、HTML 注入、WebSocket 代理）+ 接口调试 + 测试摘要 + 失败降级。

用法（在 api/ 下）：
    uv run python ../e2e-evidence/fine-tune-20261231/run_local_e2e.py            # 跑完退出
    uv run python ../e2e-evidence/fine-tune-20261231/run_local_e2e.py --hold     # 跑完保持 API/Gateway 供截图
说明：GitLab 用内存 mock（无内网 GitLab），其余全部真实执行；证据写到 logs/real-api-flow.log 与 logs/summary.json。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import signal
import socket
import stat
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
API_PORT = 18210

TMP = Path(tempfile.mkdtemp(prefix="vega-ft-e2e-"))
os.environ.update(
    {
        "VEGA_DATABASE_URL": f"sqlite+aiosqlite:///{TMP}/e2e.db",
        "VEGA_SECRET_KEY": "e2e-secret",
        "VEGA_DISABLE_SCHEDULER": "1",
        "VEGA_ADMIN_USERNAME": "admin",
        "VEGA_ADMIN_PASSWORD": "admin-pass",
        "VEGA_API_URL": f"http://127.0.0.1:{API_PORT}",
        "VEGA_RUNNER_HOME": f"{TMP}/runner-home",
        "VEGA_WORKSPACE_HOME": f"{TMP}/workspace-home",
        "VEGA_PREVIEW_PORT_START": "18100",
        "VEGA_PREVIEW_PORT_END": "18199",
        "VEGA_PREVIEW_GATEWAY_POLL_S": "0.5",
        "VEGA_PREVIEW_GATEWAY_HOST": "127.0.0.1",
        "VEGA_PREVIEW_RUNNER_HOST": "127.0.0.1",
        "VEGA_PREVIEW_PUBLIC_HOST": "127.0.0.1",
        "VEGA_PREVIEW_WEB_ORIGIN": os.environ.get("VEGA_PREVIEW_WEB_ORIGIN", "http://127.0.0.1:5175"),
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
import websockets  # noqa: E402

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
    """内存 GitLab mock：记录 update/create MR 与分支状态。"""

    def __init__(self) -> None:
        self.mrs: dict[int, dict] = {}
        self.updates: list[dict] = []
        self.created: list[dict] = []
        self._next_iid = 600
        self.branches: dict[str, str] = {}

    def set_mr(self, iid: int, **fields) -> None:
        mr = {
            "iid": iid,
            "state": "opened",
            "title": f"MR !{iid}",
            "labels": ["ai-gen"],
            "target_branch": "master",
            "source_branch": "feature/dev",
            "sha": f"sha-{iid}",
            "web_url": f"http://gitlab.e2e/team/sample/-/merge_requests/{iid}",
        }
        mr.update(fields)
        self.mrs[iid] = mr

    def install(self) -> None:
        mock = self

        async def mr_detail(self, client, project_id, mr_iid):
            if mr_iid not in mock.mrs:
                raise httpx.HTTPStatusError("404", request=httpx.Request("GET", "http://x"), response=httpx.Response(404))
            return dict(mock.mrs[mr_iid])

        async def update_mr(self, client, project_id, mr_iid, *, title=None, labels=None, target_branch=None, description=None):
            mock.updates.append({"iid": mr_iid, "title": title, "labels": labels, "target_branch": target_branch})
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
            mock._next_iid += 1
            iid = mock._next_iid
            mr = {
                "iid": iid,
                "state": "opened",
                "title": title,
                "labels": [x.strip() for x in labels.split(",") if x.strip()],
                "target_branch": target,
                "source_branch": source,
                "web_url": f"http://gitlab.e2e/team/sample/-/merge_requests/{iid}",
                "sha": "new-sha",
            }
            mock.mrs[iid] = mr
            mock.created.append({"iid": iid, "source": source, "target": target, "title": title, "labels": labels})
            return dict(mr)

        async def branch_exists(self, client, project_id, branch):
            return branch in mock.branches

        async def branch_head_sha(self, client, project_id, ref):
            return mock.branches.get(ref)

        GitlabClient.mr_detail = mr_detail  # type: ignore[method-assign]
        GitlabClient.update_mr = update_mr  # type: ignore[method-assign]
        GitlabClient.find_open_mr = find_open_mr  # type: ignore[method-assign]
        GitlabClient.create_mr = create_mr  # type: ignore[method-assign]
        GitlabClient.branch_exists = branch_exists  # type: ignore[method-assign]
        GitlabClient.branch_head_sha = branch_head_sha  # type: ignore[method-assign]


# 微调 claude stub：在 worktree 里改 app/main.py 补 totalAmount 并提交
CLAUDE_STUB = r'''#!/usr/bin/env python3
import json, pathlib, subprocess, sys

def emit(obj):
    print(json.dumps(obj, ensure_ascii=False), flush=True)

args = sys.argv[1:]
danger = "--dangerously-skip-permissions" in args
is_resume = "--resume" in args
if not danger:
    emit({"type": "assistant", "message": {"content": [{"type": "text", "text": "只读"}]}})
    emit({"type": "result", "result": "ok", "is_error": False})
    sys.exit(0)

emit({"type": "assistant", "message": {"content": [{"type": "text", "text": "正在修改 backend 返回 totalAmount…"}]}})
emit({"type": "system", "subtype": "init", "session_id": "x"})
cwd = pathlib.Path.cwd()
main_py = cwd / "app" / "main.py"
text = main_py.read_text(encoding="utf-8")
if "totalAmount" not in text:
    text = text.replace('return {"month": month}', 'return {"month": month, "totalAmount": 42}')
    main_py.write_text(text, encoding="utf-8")
# 模拟一个前端按钮文案改动
html = cwd / "server.mjs"
h = html.read_text(encoding="utf-8")
if "新增按钮" not in h:
    h = h.replace("新增</button>", "新增按钮</button>")
    html.write_text(h, encoding="utf-8")
subprocess.run(["git", "add", "-A"], check=True)
subprocess.run(
    ["git", "-c", "user.name=ft-e2e", "-c", "user.email=ft@e2e", "commit", "-m", "fix(REQ-FT-E2E): 微调按钮与接口字段"],
    check=True,
)
emit({"type": "result", "result": "已完成微调：按钮文案与接口 totalAmount 已调整，测试通过。", "is_error": False})
'''


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


SAMPLE_SERVER_JS = r'''import http from "node:http";
import crypto from "node:crypto";
const port = Number(process.env.PORT || 5173);
const html = `<!doctype html><html><head><title>Sample App</title></head><body>
<h1>样例微调应用</h1>
<div class="toolbar"><button class="add-btn">新增</button></div>
</body></html>`;
const server = http.createServer((req, res) => {
  res.setHeader("Content-Type", "text/html; charset=utf-8");
  res.setHeader("Content-Security-Policy", "default-src 'self'; script-src 'self'");
  res.end(html);
});
server.on("upgrade", (req, socket) => {
  const key = req.headers["sec-websocket-key"] || "";
  const accept = crypto.createHash("sha1").update(key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest("base64");
  socket.write("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + accept + "\r\n\r\n");
  socket.on("data", () => {});
  setTimeout(() => socket.end(), 1500);
});
server.listen(port, "0.0.0.0", () => console.log("sample devserver listening on " + port));
'''

SAMPLE_MAIN_PY = '''from fastapi import FastAPI, Query

app = FastAPI()


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/api/report/summary")
def report_summary(month: str = Query("2026-12")):
    return {"month": month}
'''

SAMPLE_TEST_PY = '''from fastapi.testclient import TestClient
from app.main import app


def test_summary_has_total_amount():
    c = TestClient(app)
    r = c.get("/api/report/summary", params={"month": "2026-12"})
    assert r.status_code == 200
    assert "totalAmount" in r.json()
'''


def _make_sample_repo() -> tuple[Path, Path]:
    """file:// 裸仓：master + feature/dev 分支；sample 项目含前端 devserver、FastAPI 后端与 pytest 用例。"""
    root = TMP / "gitroot" / "team"
    root.mkdir(parents=True, exist_ok=True)
    bare = root / "sample.git"
    work = TMP / "gitroot" / "seed"
    work.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "master", str(work)], check=True)
    (work / "package.json").write_text(
        json.dumps({"name": "sample", "scripts": {"dev": "node server.mjs", "test": "echo ok"}}),
        encoding="utf-8",
    )
    (work / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    (work / "server.mjs").write_text(SAMPLE_SERVER_JS, encoding="utf-8")
    (work / "app").mkdir()
    (work / "app" / "__init__.py").write_text("", encoding="utf-8")
    (work / "app" / "main.py").write_text(SAMPLE_MAIN_PY, encoding="utf-8")
    (work / "test_app.py").write_text(SAMPLE_TEST_PY, encoding="utf-8")
    (work / "README.md").write_text("# sample\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=work, check=True)
    subprocess.run(
        ["git", "-c", "user.name=seed", "-c", "user.email=seed@e2e", "commit", "-qm", "init: sample app"],
        cwd=work, check=True,
    )
    subprocess.run(["git", "checkout", "-qb", "feature/dev"], cwd=work, check=True)
    (work / "FEATURE.txt").write_text("dev result\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=work, check=True)
    subprocess.run(
        ["git", "-c", "user.name=seed", "-c", "user.email=seed@e2e", "commit", "-qm", "feat: dev result"],
        cwd=work, check=True,
    )
    subprocess.run(["git", "checkout", "-q", "master"], cwd=work, check=True)
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(bare)], check=True)
    return bare, work


async def seed_db() -> dict:
    from vega.models import (
        DevGroup,
        DevTask,
        Person,
        Requirement,
        RunnerNode,
        System,
        SystemOwner,
    )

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
            gitlab_base_url=f"file://{TMP}/gitroot",
            gitlab_token_enc=encrypt(get_settings().secret_key, "dummy-token"),
            webhook_secret="e2e-wh",
        )
        db.add(group)
        await db.flush()
        project = System(
            group_id=group.id,
            gitlab_project_id=1,
            path="team/sample",
            name="sample",
            code_prefix="FT",
            default_branch="master",
            mr_target_branch="master",
            preview_config={
                "backend": {
                    "cmd": f"{sys.executable} -m uvicorn app.main:app --host 0.0.0.0 --port 18055",
                    "port": 18055,
                    "health_path": "/health",
                    "cwd": ".",
                },
                # test_cmd 会带进 runner：在 worktree 里跑 pytest
                "test_cmd": f"{sys.executable} -m pytest -q",
            },
        )
        db.add(project)
        await db.flush()
        db.add(SystemOwner(system_id=project.id, person_id=person.id))
        req = Requirement(
            system_id=project.id,
            code="REQ-FT-E2E-001",
            title="样例微调需求：按钮与报表字段",
            status="claimed",
            claimant_id=person.id,
            plan_md="1. 按钮放标题右侧\n2. 报表接口返回 totalAmount",
        )
        db.add(req)
        await db.flush()
        dev = DevTask(
            requirement_id=req.id,
            system_id=project.id,
            code="TASK-REQ-FT-E2E-001-1",
            title="样例开发任务",
            status="mr_created",
            creator_id=person.id,
            branch="feature/dev",
            mr_iid=501,
            mr_url="http://gitlab.e2e/team/sample/-/merge_requests/501",
        )
        db.add(dev)
        await db.commit()
        return {
            "person_id": person.id,
            "group_id": group.id,
            "project_id": project.id,
            "req_id": req.id,
            "dev_id": dev.id,
        }


async def start_api(app) -> tuple[uvicorn.Server, str]:
    config = uvicorn.Config(app, host="127.0.0.1", port=API_PORT, log_level="warning")
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    task = asyncio.create_task(server.serve())
    for _ in range(100):
        if server.started:
            break
        await asyncio.sleep(0.05)
    return server, f"http://127.0.0.1:{API_PORT}"


async def drain_runner(runner, node_token: str, base_url: str, max_tasks: int = 10) -> list[dict]:
    from vega.runner import Runner  # noqa: F401

    done: list[dict] = []
    async with httpx.AsyncClient(
        base_url=base_url, headers={"Authorization": f"Bearer {node_token}"}, timeout=60
    ) as rc:
        for _ in range(max_tasks):
            r = await rc.get("/api/runner/next", params={"wait": 0.5})
            r.raise_for_status()
            task = r.json().get("task")
            if not task:
                break
            log(f"runner claimed task {task['id']} type={task['type']}")
            await runner.execute(task)
            done.append({"id": task["id"], "type": task["type"], "payload_keys": sorted(task["payload"].keys())})
    return done


async def main() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log(f"tmp dir: {TMP}")
    mock = MockGitlab()
    mock.install()
    mock.set_mr(501, title="feat: 原开发结果", labels=["ai-gen"], target_branch="master", source_branch="feature/dev", sha="devhead")
    bare, _work = _make_sample_repo()
    seeded = await seed_db()

    stub = TMP / "claude-stub"
    stub.write_text(CLAUDE_STUB, encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    get_settings().claude_bin = str(stub)
    get_settings().runner_home = f"{TMP}/runner-home"
    get_settings().workspace_home = f"{TMP}/workspace-home"

    from vega.main import app
    from vega.preview_gateway import PreviewGatewayManager
    from vega.runner import Runner

    api_srv, base = await start_api(app)
    gw = PreviewGatewayManager(poll_s=0.3, host="127.0.0.1")
    gw_task = asyncio.create_task(gw.run())

    async with httpx.AsyncClient(base_url=base, timeout=60) as admin:
        r = await admin.post("/api/auth/login", json={"username": "admin", "password": "admin-pass"})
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

        runner = Runner(workdir=TMP / "runner-home")
        runner.client = httpx.AsyncClient(
            base_url=base,
            headers={"Authorization": f"Bearer {node_token}"},
            timeout=60,
        )

        # 1) 创建微调线程：原开发 MR 打开 → 复用原分支 + Draft + vega-fine-tune
        r = await c.get(f"/api/requirements/{seeded['req_id']}/fine-tune")
        assert r.status_code == 200 and r.json()["can_start"], r.text
        r = await c.post(f"/api/requirements/{seeded['req_id']}/fine-tune/threads", json={})
        assert r.status_code == 200, r.text
        thread = r.json()
        tid = thread["id"]
        br = thread["branches_detail"][0]
        assert br["strategy"] == "reuse_open" and br["branch"] == "feature/dev"
        assert mock.mrs[501]["title"].startswith("Draft: ")
        assert "vega-fine-tune" in mock.mrs[501]["labels"]
        log(f"step1 thread created id={tid} branch={br['branch']} strategy={br['strategy']} MR title={mock.mrs[501]['title']} labels={mock.mrs[501]['labels']}")

        # 2) 发一轮：文字 + 元素标注；真 Runner + claude stub 修改并提交 → push → MR 更新 → 测试摘要
        r = await c.post(
            f"/api/requirements/{seeded['req_id']}/fine-tune/threads/{tid}/messages",
            json={
                "content": "把按钮放到标题右侧，报表接口补上 totalAmount",
                "annotations": [
                    {
                        "kind": "element",
                        "route": "/",
                        "selector": "button.add-btn",
                        "tag": "button",
                        "text": "新增",
                        "outer_html": '<button class="add-btn">新增</button>',
                        "note": "按钮文案改为新增按钮",
                    }
                ],
            },
        )
        assert r.status_code == 200, r.text
        log(f"step2 message posted turn_id={r.json()['turn_id']} jobs={r.json()['jobs']}")
        done_tasks = await drain_runner(runner, node_token, base)
        log(f"step2 runner tasks: {done_tasks}")
        r = await c.get(f"/api/requirements/{seeded['req_id']}/fine-tune/threads/{tid}")
        detail = r.json()
        user_turn = detail["turns"][0]
        job = user_turn["jobs"][0]
        assert job["status"] == "done", job
        assert job["commit_sha"] and job["changed_files"], job
        assert job["test_summary"] and job["test_summary"]["ok"] is True, job["test_summary"]
        assert mock.mrs[501]["title"].startswith("Draft: ") and "vega-fine-tune" in mock.mrs[501]["labels"]
        assert detail["turns"][-1]["role"] == "assistant"
        log(
            f"step2 job done commit={job['commit_sha'][:8]} changed={job['changed_files']} "
            f"test={job['test_summary'].get('summary','')[:120]!r} MR_labels={mock.mrs[501]['labels']}"
        )
        out = subprocess.run(["git", "--git-dir", str(bare), "log", "--oneline", "master..feature/dev"], capture_output=True, text=True)
        assert out.returncode == 0 and "微调" in out.stdout
        log(f"step2 bare repo new commit: {out.stdout.strip().splitlines()[0]}")

        # 3) 前端预览：自动识别 package.json dev → runner 起 node devserver → Gateway 181xx
        r = await c.post(
            f"/api/requirements/{seeded['req_id']}/fine-tune/threads/{tid}/preview/start",
            json={"kind": "frontend"},
        )
        assert r.status_code == 200, r.text
        pv = r.json()
        log(f"step3 preview start requested port={pv['public_port']} url={pv['url'][:80]}...")
        await drain_runner(runner, node_token, base)
        for _ in range(60):
            await asyncio.sleep(0.2)
            d = (await c.get(f"/api/requirements/{seeded['req_id']}/fine-tune/threads/{tid}")).json()
            fp = next((p for p in d["previews"] if p["kind"] == "frontend"), None)
            if fp and fp["status"] in ("running", "failed"):
                break
        assert fp and fp["status"] == "running", fp
        log(f"step3 frontend preview running internal_port={fp['internal_port']} command={fp['command']!r}")

        # 等 Gateway 监听就绪
        import socket as _sock

        for _ in range(50):
            s = _sock.socket()
            ok = s.connect_ex(("127.0.0.1", fp["public_port"])) == 0
            s.close()
            if ok:
                break
            await asyncio.sleep(0.1)
        # token → 302 cookie → 注入 annotate.js（剥离 CSP）
        r = await c.post(
            f"/api/requirements/{seeded['req_id']}/fine-tune/threads/{tid}/preview/start",
            json={"kind": "frontend"},
        )
        fresh = r.json()
        url = fresh["url"]
        tok = url.split("__vega_token=", 1)[1]
        async with httpx.AsyncClient(timeout=20) as raw:
            r1 = await raw.get(f"http://127.0.0.1:{fresh['public_port']}/?__vega_token={tok}", follow_redirects=False)
            assert r1.status_code == 302, (r1.status_code, r1.text[:200])
            cookie = r1.headers.get("set-cookie", "").split(";")[0]
            assert "vega_preview=" in cookie and "HttpOnly" in r1.headers.get("set-cookie", "")
            r2 = await raw.get(
                f"http://127.0.0.1:{fresh['public_port']}/",
                headers={"Cookie": cookie},
            )
            assert r2.status_code == 200
            assert "/__vega/annotate.js" in r2.text and "window.__VEGA_PREVIEW__" in r2.text
            assert "样例微调应用" in r2.text
            assert "content-security-policy" not in {k.lower() for k in r2.headers}
            r3 = await raw.get(f"http://127.0.0.1:{fresh['public_port']}/__vega/annotate.js")
            assert r3.status_code == 200 and "VEGA_ANNOTATE_LOADED" in r3.text
            log(
                f"step3 gateway auth redirect=302 cookie_httponly=yes html_injected=yes "
                f"csp_removed=yes annotate_js={len(r3.text)}B"
            )
            # WebSocket HMR 握手经 Gateway 转发（样例 devserver 101 升级）
            ws_url = f"ws://127.0.0.1:{fresh['public_port']}/hmr?__vega_token={tok}"
            async with websockets.connect(ws_url) as ws:
                log(f"step3 websocket HMR handshake through gateway: subprotocol={ws.subprotocol!r} open=yes")

        # 4) 后端预览 + 接口调试 + 测试摘要
        r = await c.post(
            f"/api/requirements/{seeded['req_id']}/fine-tune/threads/{tid}/preview/start",
            json={"kind": "backend"},
        )
        assert r.status_code == 200, r.text
        await drain_runner(runner, node_token, base)
        for _ in range(80):
            await asyncio.sleep(0.25)
            d = (await c.get(f"/api/requirements/{seeded['req_id']}/fine-tune/threads/{tid}")).json()
            bp = next((p for p in d["previews"] if p["kind"] == "backend"), None)
            if bp and bp["status"] in ("running", "failed"):
                break
        assert bp and bp["status"] == "running", bp
        log(f"step4 backend preview running internal_port={bp['internal_port']} command={bp['command']!r}")
        # 等网关监听后端端口
        for _ in range(50):
            s = _sock.socket()
            ok = s.connect_ex(("127.0.0.1", bp["public_port"])) == 0
            s.close()
            if ok:
                break
            await asyncio.sleep(0.1)
        r = await c.post(
            f"/api/requirements/{seeded['req_id']}/fine-tune/threads/{tid}/preview/api-call",
            json={"method": "GET", "path": "/api/report/summary", "query": {"month": "2026-12"}},
        )
        assert r.status_code == 200, r.text
        res = r.json()
        assert res["status"] == 200 and "totalAmount" in res["body"], res
        log(f"step4 api-call GET /api/report/summary?month=2026-12 -> HTTP {res['status']} {res['elapsed_ms']}ms body={res['body']}")

        # 5) 失败降级：故意配错前端启动命令 → failed + 日志尾部
        await c.post(
            f"/api/requirements/{seeded['req_id']}/fine-tune/threads/{tid}/preview/stop",
            json={"kind": "frontend"},
        )
        await drain_runner(runner, node_token, base)
        # 通过 DB 直接改 system.preview_config frontend（演示降级文案与日志）
        from vega.models import System

        async with sessionmaker()() as db:
            proj = await db.get(System, seeded["project_id"])
            proj.preview_config = {
                **(proj.preview_config or {}),
                "frontend": {
                    "cmd": "node -e \"console.log('missing env FOO: devserver exited'); process.exit(2)\"",
                    "port": 5174,
                    "health_path": "/",
                    "start_timeout_s": 5,
                },
            }
            await db.commit()
        r = await c.post(
            f"/api/requirements/{seeded['req_id']}/fine-tune/threads/{tid}/preview/start",
            json={"kind": "frontend"},
        )
        assert r.status_code == 200, r.text
        bad_pid = r.json()["id"]
        await drain_runner(runner, node_token, base)
        for _ in range(50):
            await asyncio.sleep(0.2)
            d = (await c.get(f"/api/requirements/{seeded['req_id']}/fine-tune/threads/{tid}")).json()
            bad = next((p for p in d["previews"] if p["id"] == bad_pid), None)
            if bad and bad["status"] in ("failed", "running"):
                break
        assert bad and bad["status"] == "failed", bad
        assert "missing env FOO" in (bad.get("log_tail") or "") or "退出" in (bad.get("error") or ""), bad
        log(f"step5 preview degrade: status={bad['status']} error={bad['error']!r} log_tail={bad['log_tail'][-120:]!r}")
        # 恢复配置并重启前端预览，供截图展示注入了 annotate 工具栏的 iframe
        async with sessionmaker()() as db:
            proj = await db.get(System, seeded["project_id"])
            cfg = dict(proj.preview_config or {})
            cfg.pop("frontend", None)
            proj.preview_config = cfg
            await db.commit()
        r = await c.post(
            f"/api/requirements/{seeded['req_id']}/fine-tune/threads/{tid}/preview/start",
            json={"kind": "frontend"},
        )
        assert r.status_code == 200, r.text
        await drain_runner(runner, node_token, base)
        for _ in range(60):
            await asyncio.sleep(0.2)
            d = (await c.get(f"/api/requirements/{seeded['req_id']}/fine-tune/threads/{tid}")).json()
            fp2 = next((p for p in d["previews"] if p["kind"] == "frontend"), None)
            if fp2 and fp2["status"] == "running":
                break

        # 6) 完成微调（另建一个只含单轮的示例需求验证去 Draft/标签 + 恢复自动流）
        from vega.models import Requirement

        mock.set_mr(
            503,
            title="feat: 完成微调示例",
            labels=["ai-gen"],
            target_branch="master",
            source_branch="feature/finish",
            sha="finishsha",
        )
        async with sessionmaker()() as db:
            req2 = Requirement(
                system_id=seeded["project_id"],
                code="REQ-FT-E2E-FINISH",
                title="完成微调验证",
                status="claimed",
                claimant_id=seeded["person_id"],
            )
            db.add(req2)
            await db.flush()
            from vega.models import DevTask

            db.add(
                DevTask(
                    requirement_id=req2.id,
                    system_id=seeded["project_id"],
                    code="TASK-REQ-FT-E2E-FINISH-1",
                    status="mr_created",
                    creator_id=seeded["person_id"],
                    branch="feature/finish",
                    mr_iid=503,
                )
            )
            await db.commit()
            req2_id = req2.id
        r = await c.post(f"/api/requirements/{req2_id}/fine-tune/threads", json={})
        t2 = r.json()["id"]
        r = await c.post(f"/api/requirements/{req2_id}/fine-tune/threads/{t2}/finish")
        assert r.status_code == 200, r.text
        assert mock.mrs[503]["title"] == "feat: 完成微调示例"
        assert "vega-fine-tune" not in mock.mrs[503]["labels"]
        log(f"step6 finish thread: MR !503 title={mock.mrs[503]['title']!r} labels={mock.mrs[503]['labels']}")

        summary = {
            "requirement_id": seeded["req_id"],
            "thread_id": tid,
            "branch": br["branch"],
            "commit_sha": job["commit_sha"],
            "changed_files": job["changed_files"],
            "test_summary": job["test_summary"],
            "frontend_preview_port": fp["public_port"],
            "backend_preview_port": bp["public_port"],
            "api_call": {"status": res["status"], "body": res["body"], "elapsed_ms": res["elapsed_ms"]},
            "degrade": {"status": bad["status"], "error": bad["error"], "log_tail": bad.get("log_tail")},
            "finish_mr": {"title": mock.mrs[503]["title"], "labels": mock.mrs[503]["labels"]},
            "gitlab_mocked": True,
            "runner": "real vega.runner + claude stub",
            "api_base": base,
        }
        (LOG_DIR / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        (LOG_DIR / "real-api-flow.log").write_text("\n".join(LOG_LINES) + "\n", encoding="utf-8")
        log("E2E FLOW PASSED")

        if HOLD:
            runtime = {
                "api_base": base,
                "req_id": seeded["req_id"],
                "thread_id": tid,
                "token": token,
                "person_id": seeded["person_id"],
            }
            Path("/tmp/vega-ft-e2e-runtime.json").write_text(json.dumps(runtime), encoding="utf-8")
            log("HOLDING for screenshots; runtime=/tmp/vega-ft-e2e-runtime.json (Ctrl-C to stop)")
            stop = asyncio.Event()
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGINT, signal.SIGTERM):
                with contextlib.suppress(NotImplementedError):
                    loop.add_signal_handler(sig, stop.set)
            async def hb():
                async with httpx.AsyncClient(base_url=base, headers={"Authorization": f"Bearer {node_token}"}) as hc:
                    while not stop.is_set():
                        with contextlib.suppress(Exception):
                            await hc.post("/api/runner/heartbeat")
                        try:
                            await asyncio.wait_for(stop.wait(), timeout=20)
                        except asyncio.TimeoutError:
                            pass

            hb_task = asyncio.create_task(hb())
            await stop.wait()
            hb_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await hb_task

    await runner.stop_previews()
    gw_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await gw_task
    api_srv.should_exit = True
    await asyncio.sleep(0.5)


if __name__ == "__main__":
    asyncio.run(main())
