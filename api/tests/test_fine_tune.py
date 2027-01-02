"""人工微调（Fine-tune）P0+P1：分支/MR 规则、多仓、权限、runner 回合、预览、Gateway、迁移幂等。"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
import pytest
from sqlalchemy import inspect, select

from conftest import TMP, login_as

from vega import fine_tune as ft
from vega.config import get_settings
from vega.db import init_db, sessionmaker
from vega.gitlab import GitlabClient
from vega.models import (
    DevTask,
    FineTuneBranch,
    FineTuneJob,
    FineTunePreview,
    FineTuneThread,
    FineTuneTurn,
    Person,
    Requirement,
    RequirementSystem,
    RunnerTask,
    System,
)
from vega.preview_gateway import PreviewTarget, create_gateway_app
from vega.runner import Runner


@pytest.fixture(autouse=True)
def _no_crg_side_effects(monkeypatch):
    monkeypatch.setattr(Runner, "_crg_sync_bg", lambda self, repo: None)
    monkeypatch.setattr(Runner, "_daemon_register", lambda self, repo: None)


async def _make_req(client, db, seeded, title: str = "微调需求") -> Requirement:
    token, person = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    r = await client.post(
        "/api/requirements",
        json={"system_id": seeded["project"].id, "title": title},
    )
    assert r.status_code == 200, r.text
    req_id = r.json()["id"]
    r = await client.post(f"/api/requirements/{req_id}/claim")
    assert r.status_code == 200, r.text
    req = await db.get(Requirement, req_id)
    await db.refresh(req)
    return req


_dev_task_seq = 0


async def _add_dev_task(
    db,
    req: Requirement,
    project: System,
    person: Person,
    *,
    branch: str,
    mr_iid: int | None = None,
    status: str = "mr_created",
    merged_at=None,
) -> DevTask:
    global _dev_task_seq
    _dev_task_seq += 1
    dev = DevTask(
        requirement_id=req.id,
        system_id=project.id,
        code=f"TASK-{req.code}-{_dev_task_seq}",
        status=status,
        creator_id=person.id,
        branch=branch,
        mr_iid=mr_iid,
        mr_url=f"http://gitlab.test/{project.path}/-/merge_requests/{mr_iid}" if mr_iid else None,
        merged_at=merged_at,
    )
    db.add(dev)
    await db.commit()
    await db.refresh(dev)
    return dev


class _GitlabMock:
    """可控的 GitlabClient mock：记录 update_mr 调用，按 iid 返回 MR 状态。"""

    def __init__(self) -> None:
        self.mrs: dict[int, dict] = {}
        self.updates: list[dict] = []
        self.created: list[dict] = []
        self.branches: dict[str, str] = {}
        self._next_iid = 100

    def set_mr(self, iid: int, **fields) -> dict:
        mr = {
            "iid": iid,
            "state": "opened",
            "title": f"MR {iid}",
            "labels": ["ai-gen"],
            "target_branch": "master",
            "source_branch": "feature/dev",
            "sha": "sha-" + str(iid),
            "web_url": f"http://gitlab.test/team/repo/-/merge_requests/{iid}",
        }
        mr.update(fields)
        self.mrs[iid] = mr
        return mr

    def install(self, monkeypatch) -> "_GitlabMock":
        mock = self

        async def mr_detail(self, client, project_id, mr_iid):
            if mr_iid not in mock.mrs:
                raise httpx.HTTPStatusError("404", request=httpx.Request("GET", "http://x"), response=httpx.Response(404))
            return dict(mock.mrs[mr_iid])

        async def update_mr(self, client, project_id, mr_iid, *, title=None, labels=None, target_branch=None, description=None):
            rec = {"iid": mr_iid, "title": title, "labels": labels, "target_branch": target_branch}
            mock.updates.append(rec)
            mr = mock.mrs.setdefault(mr_iid, {"iid": mr_iid, "state": "opened", "title": title or "", "labels": [], "target_branch": target_branch or "master", "web_url": f"http://gitlab.test/mr/{mr_iid}"})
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
                "web_url": f"http://gitlab.test/team/repo/-/merge_requests/{iid}",
                "sha": "new-sha",
            }
            mock.mrs[iid] = mr
            mock.created.append({"iid": iid, "source": source, "target": target, "title": title, "labels": labels})
            return dict(mr)

        async def branch_exists(self, client, project_id, branch):
            return branch in mock.branches

        async def branch_head_sha(self, client, project_id, ref):
            return mock.branches.get(ref)

        monkeypatch.setattr(GitlabClient, "mr_detail", mr_detail)
        monkeypatch.setattr(GitlabClient, "update_mr", update_mr)
        monkeypatch.setattr(GitlabClient, "find_open_mr", find_open_mr)
        monkeypatch.setattr(GitlabClient, "create_mr", create_mr)
        monkeypatch.setattr(GitlabClient, "branch_exists", branch_exists)
        monkeypatch.setattr(GitlabClient, "branch_head_sha", branch_head_sha)
        return mock


async def test_migration_idempotent_and_preview_config_column():
    await init_db()
    await init_db()
    async with sessionmaker()() as db:
        conn = await db.connection()
        cols = {c["name"] for c in await conn.run_sync(lambda c: inspect(c).get_columns("dev_system"))}
        assert "preview_config" in cols
        tables = set(await conn.run_sync(lambda c: inspect(c).get_table_names()))
        for t in (
            "fine_tune_thread",
            "fine_tune_turn",
            "fine_tune_job",
            "fine_tune_branch",
            "fine_tune_attachment",
            "fine_tune_preview",
            "fine_tune_event",
        ):
            assert t in tables


async def test_thread_reuses_open_mr_and_marks_draft_label(admin_client, client, db, seeded, monkeypatch):
    mr = _GitlabMock().install(monkeypatch)
    mr.set_mr(11, title="feat: 原开发 MR", labels=["ai-gen"], target_branch="nightly", source_branch="feature/dev", sha="origsha")
    req = await _make_req(client, db, seeded)
    req_id = req.id
    await _add_dev_task(db, req, seeded["project"], seeded["person"], branch="feature/dev", mr_iid=11)

    r = await client.get(f"/api/requirements/{req.id}/fine-tune")
    assert r.status_code == 200, r.text
    ov = r.json()
    assert ov["can_start"] is True
    assert ov["systems"][0]["usable"] is True
    assert ov["systems"][0]["mr_iid"] == 11

    r = await client.post(f"/api/requirements/{req_id}/fine-tune/threads", json={})
    assert r.status_code == 200, r.text
    detail = r.json()
    br = detail["branches_detail"][0]
    assert br["strategy"] == "reuse_open"
    assert br["branch"] == "feature/dev"
    assert br["mr_iid"] == 11
    assert br["base_branch"] == "nightly"
    # 会话创建即设 Draft + 标签
    assert any(
        u["iid"] == 11 and u["title"].startswith("Draft: ") and "vega-fine-tune" in (u["labels"] or "")
        for u in mr.updates
    ), mr.updates
    assert mr.mrs[11]["title"].startswith("Draft: ")


async def test_thread_merged_starts_f1_and_closed_starts_f1(admin_client, client, db, seeded, monkeypatch):
    mr = _GitlabMock().install(monkeypatch)
    req = await _make_req(client, db, seeded, "合并后微调")
    req_id = req.id
    # merged
    mr.set_mr(21, state="merged", title="feat: merged", target_branch="release", sha="headsha", merge_commit_sha="mergesha")
    await _add_dev_task(db, req, seeded["project"], seeded["person"], branch="feature/dev", mr_iid=21, status="done")
    r = await client.post(f"/api/requirements/{req_id}/fine-tune/threads", json={})
    assert r.status_code == 200, r.text
    br = r.json()["branches_detail"][0]
    assert br["strategy"] == "new_branch"
    assert br["branch"] == f"fine-tune/{req.code}/f1"
    assert br["base_sha"] == "mergesha"
    assert br["base_branch"] == "release"
    assert br["mr_iid"] is None

    # closed 未合并：从原分支 HEAD 拉 f1
    req2 = await _make_req(client, db, seeded, "关闭后微调")
    mr.set_mr(22, state="closed", title="feat: closed", target_branch="nightly", sha="closedsha")
    await _add_dev_task(db, req2, seeded["project"], seeded["person"], branch="feature/dev2", mr_iid=22)
    r = await client.post(f"/api/requirements/{req2.id}/fine-tune/threads", json={})
    assert r.status_code == 200, r.text
    br2 = r.json()["branches_detail"][0]
    assert br2["strategy"] == "new_branch"
    assert br2["branch"] == f"fine-tune/{req2.code}/f1"
    assert br2["base_sha"] == "closedsha"
    assert br2["base_branch"] == "nightly"


async def test_entry_requires_dev_result(client, db, seeded):
    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    r = await client.post("/api/requirements", json={"system_id": seeded["project"].id, "title": "无开发结果"})
    req_id = r.json()["id"]
    await client.post(f"/api/requirements/{req_id}/claim")
    r = await client.get(f"/api/requirements/{req_id}/fine-tune")
    assert r.status_code == 200
    assert r.json()["can_start"] is False
    assert r.json()["reason"]
    r = await client.post(f"/api/requirements/{req_id}/fine-tune/threads", json={})
    assert r.status_code == 400


async def test_claim_permissions_readonly_and_message(admin_client, client, db, seeded, monkeypatch):
    mr = _GitlabMock().install(monkeypatch)
    mr.set_mr(31, target_branch="master", sha="sha31")
    req = await _make_req(client, db, seeded, "权限测试")
    req_id = req.id
    await _add_dev_task(db, req, seeded["project"], seeded["person"], branch="feature/dev", mr_iid=31)
    r = await client.post(f"/api/requirements/{req_id}/fine-tune/threads", json={})
    assert r.status_code == 200
    tid = r.json()["id"]

    # 其他人只读：可以看但不能建线程/发消息/完成
    token, other = await login_as(client, db, "other-user-ft")
    client.headers["Authorization"] = f"Bearer {token}"
    assert (await client.get(f"/api/requirements/{req.id}/fine-tune")).status_code == 200
    assert (await client.get(f"/api/requirements/{req.id}/fine-tune/threads/{tid}")).status_code == 200
    assert (await client.post(f"/api/requirements/{req_id}/fine-tune/threads", json={})).status_code == 403
    assert (
        await client.post(
            f"/api/requirements/{req_id}/fine-tune/threads/{tid}/messages", json={"content": "hi"}
        )
    ).status_code == 403
    assert (await client.post(f"/api/requirements/{req.id}/fine-tune/threads/{tid}/finish")).status_code == 403

    # 认领人恢复登录后可发
    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    r = await client.post(
        f"/api/requirements/{req_id}/fine-tune/threads/{tid}/messages", json={"content": "改一下按钮"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["jobs"][0]["system_id"] == seeded["project"].id
    # 运行中不能发下一轮
    r = await client.post(
        f"/api/requirements/{req_id}/fine-tune/threads/{tid}/messages", json={"content": "再改"}
    )
    assert r.status_code == 409


async def test_multi_repo_jobs_split_and_finish(admin_client, client, db, seeded, monkeypatch):
    mr = _GitlabMock().install(monkeypatch)
    req = await _make_req(client, db, seeded, "多仓微调")
    req_id = req.id
    # 第二个系统同组
    sys2 = System(
        group_id=seeded["group"].id,
        gitlab_project_id=900 + seeded["group"].id,
        path="team/repo2",
        name="repo2",
        code_prefix="T2",
        default_branch="master",
        mr_target_branch="master",
    )
    db.add(sys2)
    await db.flush()
    db.add(RequirementSystem(requirement_id=req.id, system_id=sys2.id, role="related"))
    await db.commit()
    mr.set_mr(41, target_branch="master", sha="s41")
    mr.set_mr(42, target_branch="master", sha="s42")
    await _add_dev_task(db, req, seeded["project"], seeded["person"], branch="feature/a", mr_iid=41)
    await _add_dev_task(db, req, sys2, seeded["person"], branch="feature/b", mr_iid=42)

    r = await client.post(
        f"/api/requirements/{req.id}/fine-tune/threads",
        json={"system_ids": [seeded["project"].id, sys2.id]},
    )
    assert r.status_code == 200, r.text
    detail = r.json()
    tid = detail["id"]
    assert {b["system_id"] for b in detail["branches"]} == {seeded["project"].id, sys2.id}

    r = await client.post(
        f"/api/requirements/{req_id}/fine-tune/threads/{tid}/messages",
        json={
            "content": "两个仓都改",
            "system_ids": [seeded["project"].id, sys2.id],
            "annotations": [{"kind": "element", "selector": "button.add", "text": "新增", "note": "移到标题右侧"}],
        },
    )
    assert r.status_code == 200, r.text
    jobs = r.json()["jobs"]
    assert len(jobs) == 2
    tasks = (await db.scalars(select(RunnerTask).where(RunnerTask.type == "fine_tune_turn"))).all()
    assert len([t for t in tasks if t.payload.get("turn_id") == r.json()["turn_id"]]) == 2
    assert all("移到标题右侧" in t.payload["prompt"] for t in tasks if t.payload.get("turn_id") == r.json()["turn_id"])

    # 完成微调：活跃线程结束 + MR 去 Draft/标签
    req_id = req.id
    r = await client.post(f"/api/requirements/{req_id}/fine-tune/threads/{tid}/finish")
    assert r.status_code == 200, r.text
    db.expire_all()
    thread = await db.get(FineTuneThread, tid)
    assert thread.status == "finished"
    assert not await ft.has_active_fine_tune(db, req_id)


async def test_annotations_carry_page_route_and_url_into_prompt_and_turn(
    admin_client, client, db, seeded, monkeypatch
):
    mr = _GitlabMock().install(monkeypatch)
    mr.set_mr(61, target_branch="master", sha="sha61")
    req = await _make_req(client, db, seeded, "批注页面上下文")
    req_id = req.id
    await _add_dev_task(db, req, seeded["project"], seeded["person"], branch="feature/dev", mr_iid=61)
    r = await client.post(f"/api/requirements/{req_id}/fine-tune/threads", json={})
    assert r.status_code == 200, r.text
    tid = r.json()["id"]
    annotations = [
        {
            "kind": "element",
            "route": "#/operation-log",
            "url": "http://127.0.0.1:18100/#/operation-log",
            "selector": "button.filter",
            "text": "筛选",
            "note": "按钮位置不对",
        },
        {
            "kind": "page",
            "route": "#/list",
            "url": "http://127.0.0.1:18100/#/list",
            "note": "列表页整体间距",
        },
    ]
    r = await client.post(
        f"/api/requirements/{req_id}/fine-tune/threads/{tid}/messages",
        json={"content": "批量看这两个页面", "annotations": annotations},
    )
    assert r.status_code == 200, r.text
    turn_id = r.json()["turn_id"]
    tasks = (await db.scalars(select(RunnerTask).where(RunnerTask.type == "fine_tune_turn"))).all()
    mine = [t for t in tasks if t.payload.get("turn_id") == turn_id]
    assert len(mine) == 1
    prompt = mine[0].payload["prompt"]
    assert "#/operation-log" in prompt
    assert "http://127.0.0.1:18100/#/operation-log" in prompt
    assert "类型: 页面引用" in prompt
    assert "#/list" in prompt

    detail_r = await client.get(f"/api/requirements/{req_id}/fine-tune/threads/{tid}")
    assert detail_r.status_code == 200
    user_turn = next(t for t in detail_r.json()["turns"] if t["id"] == turn_id)
    assert user_turn["annotations"][0]["route"] == "#/operation-log"
    assert user_turn["annotations"][0]["url"] == "http://127.0.0.1:18100/#/operation-log"
    assert user_turn["annotations"][1]["kind"] == "page"
    assert user_turn["annotations"][1]["route"] == "#/list"


async def test_midway_merge_switches_to_next_fine_tune_branch(admin_client, client, db, seeded, monkeypatch):
    mr = _GitlabMock().install(monkeypatch)
    req = await _make_req(client, db, seeded, "中途合并")
    req_id, req_code = req.id, req.code
    mr.set_mr(51, state="merged", target_branch="master", sha="h51", merge_commit_sha="m51")
    await _add_dev_task(db, req, seeded["project"], seeded["person"], branch="feature/dev", mr_iid=51, status="done")
    r = await client.post(f"/api/requirements/{req_id}/fine-tune/threads", json={})
    assert r.status_code == 200
    tid = r.json()["id"]
    br = r.json()["branches_detail"][0]
    assert br["branch"] == f"fine-tune/{req_code}/f1"

    # 第一轮发消息并模拟 runner 成功 → 建/更新 Draft MR !100
    r = await client.post(f"/api/requirements/{req_id}/fine-tune/threads/{tid}/messages", json={"content": "第一轮"})
    assert r.status_code == 200
    job_id = r.json()["jobs"][0]["job_id"]
    task_id = r.json()["jobs"][0]["task_id"]
    # 用 runner endpoint 上报结果
    node_token = (await admin_client.post("/api/runner-nodes", json={"name": f"node-ft-{tid}"})).json()["token"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=__import__("vega.main", fromlist=["app"]).app),
        base_url="http://api.test",
        headers={"Authorization": f"Bearer {node_token}"},
    ) as rc:
        # 先认领任务（runner 归属校验）
        t = await db.get(RunnerTask, task_id)
        node_id = t.runner_id
        assert node_id is None
        # 直接模拟 runner 认领：设置 runner_id 为该节点
        from vega.models import RunnerNode

        node = await db.scalar(select(RunnerNode).where(RunnerNode.name == f"node-ft-{tid}"))
        t.runner_id = node.id
        t.status = "running"
        job = await db.get(FineTuneJob, job_id)
        job.status = "running"
        await db.commit()
        r = await rc.post(
            f"/api/runner/tasks/{task_id}/result",
            json={
                "status": "done",
                "data": {
                    "status": "pushed",
                    "branch": br["branch"],
                    "commit_sha": "commit-f1",
                    "start_sha": "m51",
                    "changed_files": ["a.ts"],
                    "test_summary": {"cmd": "npm test", "ok": True, "summary": "ok"},
                    "text": "改好了",
                },
            },
        )
        assert r.status_code == 200, r.text

    db.expire_all()
    job = await db.get(FineTuneJob, job_id)
    assert job.status == "done", job.error
    created_iid = job.mr_iid
    assert created_iid is not None
    branch = await db.scalar(select(FineTuneBranch).where(FineTuneBranch.thread_id == tid))
    assert branch.last_sha == "commit-f1"
    assert branch.mr_iid == created_iid
    assert mr.created and mr.created[-1]["source"] == f"fine-tune/{req_code}/f1"
    assert "vega-fine-tune" in mr.created[-1]["labels"]
    # assistant 回合已生成
    turns = (await db.scalars(select(FineTuneTurn).where(FineTuneTurn.thread_id == tid).order_by(FineTuneTurn.seq))).all()
    assert [t.role for t in turns] == ["user", "assistant"]
    assert "commit-f1" in turns[1].content

    # 中途 MR !100 被合并：下一轮自动切 f2
    mr.mrs[created_iid].update({"state": "merged", "merge_commit_sha": "m100", "target_branch": "master"})
    r = await client.post(f"/api/requirements/{req_id}/fine-tune/threads/{tid}/messages", json={"content": "第二轮"})
    assert r.status_code == 200, r.text
    db.expire_all()
    branch = await db.scalar(select(FineTuneBranch).where(FineTuneBranch.thread_id == tid))
    assert branch.branch == f"fine-tune/{req_code}/f2"
    assert branch.base_sha == "m100"
    assert branch.mr_iid is None
    assert branch.strategy == "new_branch"


async def test_finish_thread_clears_draft_and_label(admin_client, client, db, seeded, monkeypatch):
    mr = _GitlabMock().install(monkeypatch)
    mr.set_mr(61, title="feat: 原 MR", labels=["ai-gen"], target_branch="master", sha="s61")
    req = await _make_req(client, db, seeded, "完成微调")
    req_id = req.id
    await _add_dev_task(db, req, seeded["project"], seeded["person"], branch="feature/dev", mr_iid=61)
    r = await client.post(f"/api/requirements/{req_id}/fine-tune/threads", json={})
    tid = r.json()["id"]
    assert await ft.has_active_fine_tune(db, req.id)
    r = await client.post(f"/api/requirements/{req.id}/fine-tune/threads/{tid}/finish")
    assert r.status_code == 200, r.text
    assert mr.mrs[61]["title"] == "feat: 原 MR"
    assert "vega-fine-tune" not in mr.mrs[61]["labels"]
    assert not await ft.has_active_fine_tune(db, req.id)


async def test_autoflow_skips_active_fine_tune_and_labeled_mr(db, seeded, monkeypatch):
    from vega.autoflow import try_autoflow
    from vega.models import MrReview

    req = await db.get(Requirement, None) if False else None
    # 直接造需求 + 任务 + 审核通过记录
    person = await db.get(Person, seeded["person"].id)
    req = Requirement(
        system_id=seeded["project"].id,
        code="REQ-TEST-FT-AF",
        title="自动流暂停",
        status="claimed",
        claimant_id=person.id,
    )
    db.add(req)
    await db.flush()
    dev = DevTask(
        requirement_id=req.id,
        system_id=seeded["project"].id,
        code="TASK-AF-1",
        status="mr_created",
        creator_id=person.id,
        branch="feature/af",
        mr_iid=77,
    )
    db.add(dev)
    thread = FineTuneThread(requirement_id=req.id, title="t", status="active", created_by=person.id)
    db.add(thread)
    await db.commit()
    review = MrReview(
        system_id=seeded["project"].id,
        group_id=seeded["group"].id,
        mr_iid=77,
        head_sha="headsha-af",
        title="feat",
        changed_files=[],
        verdict="approve",
        commented=True,
    )
    db.add(review)
    await db.commit()

    calls: list[str] = []

    class _GL:
        async def mr_detail(self, client, project_id, mr_iid):
            calls.append("mr_detail")
            return {"state": "opened", "draft": False, "title": "feat", "labels": ["ai-gen"], "target_branch": "master", "sha": "headsha-af"}

        async def merge_mr(self, *a, **k):
            calls.append("merge")
            return {}

    await try_autoflow(db, seeded["group"], seeded["project"], review, _GL(), object())
    assert "merge" not in calls
    assert review.flow_state != "merged"

    # 线程结束后：带 vega-fine-tune 标签或 Draft 的 MR 仍显式跳过
    thread.status = "finished"
    await db.commit()
    calls.clear()

    class _GLLabeled(_GL):
        async def mr_detail(self, client, project_id, mr_iid):
            calls.append("mr_detail")
            return {"state": "opened", "draft": False, "title": "Draft: feat", "labels": ["ai-gen", "vega-fine-tune"], "target_branch": "master", "sha": "headsha-af"}

    review.flow_state = ""
    await try_autoflow(db, seeded["group"], seeded["project"], review, _GLLabeled(), object())
    assert "merge" not in calls
    await db.delete(review)
    await db.commit()


async def test_runner_fine_tune_turn_and_payload(admin_client, client, db, seeded, claude_stub, monkeypatch):
    """真 git 裸仓 + Runner + claude stub：微调回合推送分支、更新 MR、保留 ft worktree。"""
    from vega.main import app

    # file:// 裸仓（复用 test_dev_task_flow 的布局）
    base = TMP / "gitroot-ft" / "team"
    base.mkdir(parents=True, exist_ok=True)
    bare = base / "repo-ft.git"
    work = TMP / "gitroot-ft" / "seed"
    if not bare.exists():
        work.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", "-b", "master", str(work)], check=True)
        (work / "README.md").write_text("# repo", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=work, check=True)
        subprocess.run(["git", "-c", "user.name=seed", "-c", "user.email=seed@t", "commit", "-qm", "init"], cwd=work, check=True)
        # 原开发分支
        subprocess.run(["git", "checkout", "-qb", "feature/ft-dev"], cwd=work, check=True)
        (work / "APP.txt").write_text("old", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=work, check=True)
        subprocess.run(["git", "-c", "user.name=seed", "-c", "user.email=seed@t", "commit", "-qm", "feat: dev"], cwd=work, check=True)
        subprocess.run(["git", "clone", "-q", "--bare", str(work), str(bare)], check=True)
        subprocess.run(["git", "checkout", "-q", "master"], cwd=work, check=True)

    # 组/项目指向 file:// gitroot，项目仓 path=team/repo-ft
    project = seeded["project"]
    group = seeded["group"]
    project_id = project.id
    project.path = "team/repo-ft"
    project.mr_target_branch = "master"
    group.gitlab_base_url = f"file://{TMP}/gitroot-ft"
    await db.commit()

    mr = _GitlabMock().install(monkeypatch)
    mr.set_mr(71, title="feat: 原开发", labels=["ai-gen"], target_branch="master", source_branch="feature/ft-dev", sha="devhead")
    req = await _make_req(client, db, seeded, "Runner 微调")
    req_id = req.id
    await _add_dev_task(db, req, project, seeded["person"], branch="feature/ft-dev", mr_iid=71)

    r = await client.post(f"/api/requirements/{req_id}/fine-tune/threads", json={})
    assert r.status_code == 200, r.text
    tid = r.json()["id"]
    r = await client.post(
        f"/api/requirements/{req_id}/fine-tune/threads/{tid}/messages",
        json={
            "content": "把按钮挪到标题右侧",
            "annotations": [
                {
                    "kind": "element",
                    "route": "/list",
                    "selector": "button.add",
                    "text": "新增",
                    "outer_html": '<button class="add">新增</button>',
                    "note": "放到标题右侧",
                }
            ],
        },
    )
    assert r.status_code == 200, r.text
    task_id = r.json()["jobs"][0]["task_id"]
    job_id = r.json()["jobs"][0]["job_id"]

    rt = await admin_client.post("/api/runner-nodes", json={"name": f"node-ft-run-{tid}"})
    node_token = rt.json()["token"]
    runner = Runner(workdir=TMP / f"runner-home-ft-{tid}")
    runner.client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://api.test",
        headers={"Authorization": f"Bearer {node_token}"},
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://api.test",
        headers={"Authorization": f"Bearer {node_token}"},
    ) as rc:
        # 任务粘性到了某个 runner？没人认领时 sticky_runner_id 是创建时选的在线 runner（node-default）。
        # 把任务改派给当前节点以保证可被 next 领取。
        task = await db.get(RunnerTask, task_id)
        task.payload = {**task.payload, "sticky_runner_id": rt.json()["id"]}
        # 共享测试库里可能有其它用例遗留的 queued 任务（plan_turn 优先级更高），先取消避免抢单
        from sqlalchemy import update

        await db.execute(
            update(RunnerTask)
            .where(RunnerTask.status == "queued", RunnerTask.id != task_id)
            .values(status="cancelled")
        )
        await db.commit()
        r = await rc.get("/api/runner/next", params={"wait": 3})
        claimed = r.json()["task"]
        first_session_id = claimed["payload"]["session_id"]
        assert claimed and claimed["type"] == "fine_tune_turn"
        assert claimed["payload"]["resume"] is False
        assert claimed["payload"]["existing_branch"] is True
        assert "按钮挪到标题右侧" in claimed["payload"]["prompt"]
        assert "outer_html" in claimed["payload"]["prompt"]
        assert "vega-fine-tune" not in claimed["payload"]["prompt"]  # 标签只落 MR

    await runner.execute(claimed)

    db.expire_all()
    job = await db.get(FineTuneJob, job_id)
    assert job.status == "done", job.error
    assert job.commit_sha
    assert job.changed_files and "IMPLEMENTED.txt" in job.changed_files
    assert job.mr_iid == 71
    assert any(
        u["iid"] == 71 and (u["title"] or "").startswith("Draft: ") and "vega-fine-tune" in (u["labels"] or "")
        for u in mr.updates
    )
    branch = await db.scalar(select(FineTuneBranch).where(FineTuneBranch.thread_id == tid))
    assert branch.last_sha == job.commit_sha
    # worktree 跨轮保留在 ft-{thread}-{system}
    wt = TMP / f"runner-home-ft-{tid}" / "worktrees" / f"ft-{tid}-{project_id}"
    assert wt.is_dir() and (wt / "IMPLEMENTED.txt").exists()
    # 裸仓上分支有新提交
    out = subprocess.run(["git", "--git-dir", str(bare), "log", "--oneline", "master..feature/ft-dev"], capture_output=True, text=True)
    assert out.returncode == 0 and "stub" in out.stdout

    # 第二轮：resume=True（线程级 session 续跑）
    r = await client.post(
        f"/api/requirements/{req_id}/fine-tune/threads/{tid}/messages", json={"content": "第二轮继续"}
    )
    assert r.status_code == 200, r.text
    task2_id = r.json()["jobs"][0]["task_id"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://api.test",
        headers={"Authorization": f"Bearer {node_token}"},
    ) as rc:
        task2 = await db.get(RunnerTask, task2_id)
        assert task2.payload["resume"] is True
        assert task2.payload["session_id"] == first_session_id


async def test_preview_start_stop(admin_client, client, db, seeded, monkeypatch):
    mr = _GitlabMock().install(monkeypatch)
    mr.set_mr(81, target_branch="master", sha="s81")
    req = await _make_req(client, db, seeded, "预览测试")
    req_id = req.id
    project_id = seeded["project"].id
    await _add_dev_task(db, req, seeded["project"], seeded["person"], branch="feature/dev", mr_iid=81)
    r = await client.post(f"/api/requirements/{req_id}/fine-tune/threads", json={})
    tid = r.json()["id"]
    assert r.json()["title"] == "预览测试 人工调整"

    # 缺少 system_id 直接 422，不再静默回退 branches[0]
    assert (
        await client.post(
            f"/api/requirements/{req_id}/fine-tune/threads/{tid}/preview/start", json={"kind": "frontend"}
        )
    ).status_code == 422

    r = await client.post(
        f"/api/requirements/{req_id}/fine-tune/threads/{tid}/preview/start",
        json={"kind": "frontend", "system_id": project_id},
    )
    assert r.status_code == 200, r.text
    pv = r.json()
    assert pv["status"] == "starting"
    assert pv["system_id"] == project_id
    assert pv["url"] and "__vega_token=" in pv["url"]
    assert 18200 <= pv["public_port"] <= 18299
    pid = pv["id"]
    preview_row = await db.get(FineTunePreview, pid)
    start_task_id = preview_row.runner_task_id
    assert start_task_id

    # 非认领人不能启动/停止
    token_other, _ = await login_as(client, db, "other-ft-preview")
    client.headers["Authorization"] = f"Bearer {token_other}"
    assert (
        await client.post(
            f"/api/requirements/{req_id}/fine-tune/threads/{tid}/preview/start",
            json={"kind": "frontend", "system_id": project_id},
        )
    ).status_code == 403
    token_owner, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token_owner}"

    # 仅允许前端预览：backend 请求被明确拒绝，接口调试入口已移除
    r = await client.post(
        f"/api/requirements/{req_id}/fine-tune/threads/{tid}/preview/start",
        json={"kind": "backend", "system_id": project_id},
    )
    assert r.status_code == 422, r.text
    r = await client.post(
        f"/api/requirements/{req_id}/fine-tune/threads/{tid}/preview/stop",
        json={"kind": "backend", "system_id": project_id},
    )
    assert r.status_code == 422, r.text
    r = await client.post(
        f"/api/requirements/{req_id}/fine-tune/threads/{tid}/preview/api-call",
        json={"method": "GET", "path": "/x"},
    )
    assert r.status_code == 404

    # 模拟 runner 上报 preview_start 成功
    node_token = (await admin_client.post("/api/runner-nodes", json={"name": f"node-pv-{tid}"})).json()["token"]
    from vega.models import RunnerNode

    node = await db.scalar(select(RunnerNode).where(RunnerNode.name == f"node-pv-{tid}"))
    node_id = node.id
    start_task = await db.get(RunnerTask, start_task_id)
    start_task.runner_id = node_id
    start_task.status = "running"
    await db.commit()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=__import__("vega.main", fromlist=["app"]).app),
        base_url="http://api.test",
        headers={"Authorization": f"Bearer {node_token}"},
    ) as rc:
        r = await rc.post(
            f"/api/runner/tasks/{start_task_id}/result",
            json={
                "status": "done",
                "data": {
                    "status": "running",
                    "internal_port": 5173,
                    "command": "pnpm dev",
                    "log_tail": "ready",
                },
            },
        )
        assert r.status_code == 200, r.text
    db.expire_all()
    preview_row = await db.get(FineTunePreview, pid)
    assert preview_row.status == "running"
    assert preview_row.internal_port == 5173
    assert preview_row.token_enc

    # 停止预览：失效 token、状态 stopped
    r = await client.post(
        f"/api/requirements/{req_id}/fine-tune/threads/{tid}/preview/stop",
        json={"kind": "frontend", "system_id": project_id},
    )
    assert r.status_code == 200, r.text
    db.expire_all()
    preview_row = await db.get(FineTunePreview, pid)
    assert preview_row.status == "stopped"
    assert preview_row.token_hash is None and preview_row.token_enc is None


async def test_gateway_auth_inject_and_proxy(monkeypatch):
    """Gateway：token 换 cookie 跳转、未授权 401/403、HTML 注入、CSP 剥离、静态 annotate.js、API 头 token。"""

    class Handler(BaseHTTPRequestHandler):
        seen: list[dict] = []

        def log_message(self, *a):
            pass

        def do_GET(self):
            Handler.seen.append({"path": self.path, "headers": dict(self.headers)})
            if self.path.startswith("/api"):
                body = json.dumps({"ok": True}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            body = b"<html><head><title>App</title></head><body><h1>Hello Dev</h1></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    up_port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    token = ft.sign_preview_token(
        7, 3, 5, "frontend", web_origin="http://vega.test:8180"
    )
    target = PreviewTarget(
        preview_id=1,
        thread_id=3,
        system_id=5,
        kind="frontend",
        internal_port=up_port,
        web_origin="http://vega.test:8180",
        token=token,
    )

    async def fake_resolve(port: int, tok: str):
        if tok == token:
            return target
        return None

    app = create_gateway_app(
        18101,
        resolve=fake_resolve,
        upstream_override=lambda t: f"http://127.0.0.1:{up_port}",
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:18101") as c:
        # 未授权
        r = await c.get("/")
        assert r.status_code == 401
        r = await c.get("/?__vega_token=bad.token")
        assert r.status_code == 403
        # 过期 token
        expired = ft.sign_preview_token(7, 3, 5, "frontend", ttl_s=-1)
        assert ft.verify_preview_token(expired) is None
        r = await c.get(f"/?__vega_token={expired}")
        assert r.status_code == 403

        # 有效 query token → 302 换 HttpOnly cookie 并去 token
        r = await c.get(f"/list?tab=1&__vega_token={token}", follow_redirects=False)
        assert r.status_code == 302
        assert r.headers["location"] == "/list?tab=1"
        set_cookie = r.headers.get("set-cookie", "")
        assert "vega_preview=" in set_cookie and "HttpOnly" in set_cookie

        # 带 cookie 请求 HTML → 注入脚本、配置、剥离 CSP/X-Frame-Options
        r = await c.get("/list?tab=1", headers={"Cookie": f"vega_preview={token}"})
        assert r.status_code == 200
        html = r.text
        assert "/__vega/annotate.js" in html
        assert "/__vega/html2canvas.min.js" in html
        assert "window.__VEGA_PREVIEW__" in html
        assert '"web_origin": "http://vega.test:8180"' in html
        assert "content-security-policy" not in {k.lower() for k in r.headers}
        assert "x-frame-options" not in {k.lower() for k in r.headers}
        assert "<h1>Hello Dev</h1>" in html

        # 静态 annotate.js
        r = await c.get("/__vega/annotate.js")
        assert r.status_code == 200
        assert "VEGA_ANNOTATE_LOADED" in r.text
        r = await c.get("/__vega/html2canvas.min.js")
        assert r.status_code == 200 and len(r.content) > 1000

        # API 头 token：不注入 HTML、透传 JSON，并剥离预览 cookie/token 头
        r = await c.get("/api/data", headers={"X-Vega-Preview-Token": token})
        assert r.status_code == 200 and r.json() == {"ok": True}
        last_seen = Handler.seen[-1]
        assert last_seen["path"] == "/api/data"
        assert last_seen["headers"].get("Accept-Encoding") == "identity"

        # 无效 token（header）403
        r = await c.get("/api/data", headers={"X-Vega-Preview-Token": "bad"})
        assert r.status_code == 403

        # 错误 token 不会出现在上游请求头
        assert all("vega_preview" not in (v or "") for h in Handler.seen for k, v in h["headers"].items() if k.lower() == "cookie")

        # query 原样透传（只摘 token）：无值参数不能被重写成 `lang.css=`，否则 Vite SFC 样式请求会被当 CSS 原文返回
        r = await c.get(
            "/api/vite.css?tab=1&vue&type=style&lang.css",
            headers={"Cookie": f"vega_preview={token}"},
        )
        assert r.status_code == 200
        assert Handler.seen[-1]["path"] == "/api/vite.css?tab=1&vue&type=style&lang.css"
        from vega.preview_gateway import _strip_token_query

        assert _strip_token_query("tab=1&vue&type=style&lang.css&__vega_token=x") == "tab=1&vue&type=style&lang.css"
        assert _strip_token_query("__vega_token=x&a=1") == "a=1"

    srv.shutdown()


async def test_preview_runner_spec_sources_and_env_whitelist(tmp_path, monkeypatch):
    from vega import preview_runner as pr

    # 自动识别 package.json dev（vite）
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"dev": "vite", "test": "vitest run"}, "devDependencies": {"vite": "^5"}}),
        encoding="utf-8",
    )
    (tmp_path / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    spec = pr.resolve_preview_spec(tmp_path, "frontend", {})
    assert spec.source == "auto"
    assert "pnpm run dev" in spec.cmd and "--host 0.0.0.0" in spec.cmd and spec.port == 5173
    assert spec.test_cmd == "vitest run"

    # 仓库 .vega/preview.json 覆盖自动识别
    (tmp_path / ".vega").mkdir()
    (tmp_path / ".vega" / "preview.json").write_text(
        json.dumps({"frontend": {"cmd": "npm run custom", "port": 4100, "health_path": "/health", "env": {"A": "1"}}, "test_cmd": "echo ok"}),
        encoding="utf-8",
    )
    spec = pr.resolve_preview_spec(tmp_path, "frontend", {})
    assert spec.source == "repo" and spec.cmd == "npm run custom" and spec.port == 4100 and spec.cwd == "."

    # system.preview_config 优先级最高
    spec = pr.resolve_preview_spec(
        tmp_path,
        "frontend",
        {"frontend": {"cmd": "pnpm dev --host 0.0.0.0", "port": 4200, "health_path": "/"}, "test_cmd": "pytest -q"},
    )
    assert spec.source == "system" and spec.port == 4200 and spec.test_cmd == "pytest -q"

    # 后端 FastAPI 自动识别
    bdir = tmp_path / "backend"
    bdir.mkdir()
    (bdir / "app").mkdir()
    (bdir / "app" / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n", encoding="utf-8")
    bspec = pr.resolve_preview_spec(bdir, "backend", {})
    assert bspec.source == "auto" and "uvicorn app.main:app" in bspec.cmd and bspec.port == 8000

    # 无配置无入口 → 明确降级错误
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(RuntimeError, match="预览配置"):
        pr.resolve_preview_spec(empty, "frontend", {})

    # env 白名单：不透传平台密钥 / VEGA_*
    monkeypatch.setenv("VEGA_SECRET_KEY", "top-secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")
    monkeypatch.setenv("DATABASE_URL", "postgres://x")
    spec = pr.PreviewSpec(cmd="x", port=1234, health_path="/", env={"MY_VAR": "v", "VEGA_SECRET_KEY": "hack"}, cwd=".", source="system")
    env = pr.build_preview_env(spec, "ft-1-2-frontend")
    assert env["MY_VAR"] == "v"
    assert "VEGA_SECRET_KEY" not in env and "ANTHROPIC_API_KEY" not in env and "DATABASE_URL" not in env
    assert env["VEGA_PREVIEW_TAG"] == "ft-1-2-frontend"


async def test_preview_runner_real_process_start_health_and_stop(tmp_path):
    from vega import preview_runner as pr

    # 找一个空闲端口
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()

    mgr = pr.PreviewManager(tmp_path)
    data = await mgr.start(
        thread_id=999,
        system_id=888,
        kind="frontend",
        worktree=tmp_path,
        system_preview_config={
            "frontend": {
                "cmd": f"{sys.executable} -m http.server {port} --bind 0.0.0.0",
                "port": port,
                "health_path": "/",
            }
        },
    )
    assert data["status"] == "running", data
    assert data["internal_port"] == port
    assert pr.port_in_use(port)
    stopped = await mgr.stop(thread_id=999, system_id=888, kind="frontend")
    assert stopped["status"] == "stopped"
    await asyncio.sleep(0.8)
    assert not pr.port_in_use(port)

    # 配错配置：命令立即退出 → 失败 + 日志尾部
    s2 = socket.socket()
    s2.bind(("127.0.0.1", 0))
    bad_port = s2.getsockname()[1]
    s2.close()
    bad = await mgr.start(
        thread_id=999,
        system_id=888,
        kind="backend",
        worktree=tmp_path,
        system_preview_config={
            "backend": {
                "cmd": f"{sys.executable} -c \"print('boom missing config'); raise SystemExit(3)\"",
                "port": bad_port,
                "health_path": "/",
                "start_timeout_s": 5,
            }
        },
    )
    assert bad["status"] == "failed"
    assert bad["error"]
    assert "boom missing config" in bad.get("log_tail", "")


async def test_gateway_db_resolution_inject_and_websocket(db, seeded, monkeypatch):
    """Gateway 默认 DB resolver：token_hash + 线程活跃校验；真实 uvicorn 监听 HTTP + WebSocket 代理。"""
    import uvicorn
    import websockets

    from vega.models import RunnerNode  # noqa: F401
    from vega.preview_gateway import create_gateway_app

    settings = get_settings()
    monkeypatch.setattr(settings, "preview_runner_host", "127.0.0.1", raising=False)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = b"<html><body><div id='app'>DB Gateway</div></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    http_srv = HTTPServer(("127.0.0.1", 0), Handler)
    http_port = http_srv.server_address[1]
    threading.Thread(target=http_srv.serve_forever, daemon=True).start()

    async def echo(ws):
        try:
            async for msg in ws:
                await ws.send("echo:" + str(msg))
        except Exception:
            pass

    ws_server = await websockets.serve(echo, "127.0.0.1", 0)
    ws_port = ws_server.sockets[0].getsockname()[1]

    # 造活跃线程 + running 预览（直接落库）
    person = await db.get(Person, seeded["person"].id)
    req = Requirement(
        system_id=seeded["project"].id,
        code=f"REQ-FT-GW-{int(time.time() * 1000) % 100000}",
        title="网关 DB 校验",
        status="claimed",
        claimant_id=person.id,
    )
    db.add(req)
    await db.flush()
    thread = FineTuneThread(requirement_id=req.id, title="gw", status="active", created_by=person.id)
    db.add(thread)
    await db.flush()
    token = ft.sign_preview_token(person.id, thread.id, seeded["project"].id, "frontend", web_origin="http://vega.test:8180")
    token_hash = ft.preview_token_hash(token)
    token_backend = ft.sign_preview_token(person.id, thread.id, seeded["project"].id, "backend", web_origin="http://vega.test:8180")
    p1 = FineTunePreview(
        thread_id=thread.id,
        system_id=seeded["project"].id,
        kind="frontend",
        public_port=18177,
        internal_port=http_port,
        token_hash=token_hash,
        status="running",
        last_active_at=ft.utcnow(),
    )
    p2 = FineTunePreview(
        thread_id=thread.id,
        system_id=seeded["project"].id,
        kind="backend",
        public_port=18178,
        internal_port=ws_port,
        token_hash=ft.preview_token_hash(token_backend),
        status="running",
        last_active_at=ft.utcnow(),
    )
    db.add_all([p1, p2])
    await db.commit()

    async def _serve(public_port: int):
        config = uvicorn.Config(create_gateway_app(public_port), host="127.0.0.1", port=0, log_level="warning", lifespan="off")
        server = uvicorn.Server(config)
        asyncio.create_task(server.serve())
        for _ in range(100):
            if server.started and server.servers:
                break
            await asyncio.sleep(0.05)
        port = server.servers[0].sockets[0].getsockname()[1]
        return server, port

    srv, gw_port = await _serve(18177)
    ws_gw_srv, ws_gw_port = await _serve(18178)
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{gw_port}") as c:
            # 无 token 401
            r = await c.get("/")
            assert r.status_code == 401
            # query token → 302 cookie
            r = await c.get(f"/?__vega_token={token}", follow_redirects=False)
            assert r.status_code == 302
            # cookie 访问：注入 + 无 CSP
            r = await c.get("/", headers={"Cookie": f"vega_preview={token}"})
            assert r.status_code == 200
            assert "window.__VEGA_PREVIEW__" in r.text and "DB Gateway" in r.text
            assert "/__vega/annotate.js" in r.text

            # 停掉线程后 token 失效 403
            thread.status = "finished"
            await db.commit()
            r = await c.get("/", headers={"Cookie": f"vega_preview={token}"})
            assert r.status_code == 403
            thread.status = "active"
            await db.commit()

        # WebSocket（HMR）：带 query token 连接，经 Gateway 转发到内网端口
        async with websockets.connect(f"ws://127.0.0.1:{ws_gw_port}/hmr?__vega_token={token_backend}") as ws:
            await ws.send("ping")
            got = await asyncio.wait_for(ws.recv(), timeout=3)
            assert got == "echo:ping"
        # 无效 token 被拒
        with pytest.raises(Exception):
            async with websockets.connect(f"ws://127.0.0.1:{ws_gw_port}/hmr?__vega_token=bad.bad") as ws:
                await asyncio.wait_for(ws.recv(), timeout=1)
    finally:
        srv.should_exit = True
        ws_gw_srv.should_exit = True
        http_srv.shutdown()
        ws_server.close()
        await ws_server.wait_closed()
        p1.status = "stopped"
        p2.status = "stopped"
        thread.status = "finished"
        await db.commit()


async def test_auto_detected_preview_commands_use_allocated_port(tmp_path):
    """自动识别（vite/next/uvicorn/django/maven）把分配到的端口传进启动命令；自定义配置忽略覆盖仍用其 port。"""
    from vega import preview_runner as pr

    # vite：--host 0.0.0.0 --port <allocated>
    vdir = tmp_path / "vite-app"
    vdir.mkdir()
    (vdir / "package.json").write_text(
        json.dumps({"scripts": {"dev": "vite"}, "devDependencies": {"vite": "^5"}}),
        encoding="utf-8",
    )
    (vdir / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    spec = pr.resolve_preview_spec(vdir, "frontend", {}, port_override=6101)
    assert spec.source == "auto" and spec.auto_port is True
    assert spec.port == 6101 and "--port 6101" in spec.cmd and "--host 0.0.0.0" in spec.cmd
    assert pr.build_preview_env(spec, "ft-1-1-frontend")["PORT"] == "6101"

    # next：-p <allocated>
    ndir = tmp_path / "next-app"
    ndir.mkdir()
    (ndir / "package.json").write_text(
        json.dumps({"scripts": {"dev": "next dev"}, "dependencies": {"next": "^14"}}),
        encoding="utf-8",
    )
    (ndir / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    nspec = pr.resolve_preview_spec(ndir, "frontend", {}, port_override=6102)
    assert nspec.auto_port and nspec.port == 6102 and "-p 6102" in nspec.cmd

    # FastAPI/uvicorn：--port <allocated>
    bdir = tmp_path / "fastapi-app"
    bdir.mkdir()
    (bdir / "app").mkdir()
    (bdir / "app" / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n", encoding="utf-8")
    bspec = pr.resolve_preview_spec(bdir, "backend", {}, port_override=6103)
    assert bspec.auto_port and bspec.port == 6103 and "--port 6103" in bspec.cmd

    # Django：runserver 0.0.0.0:<allocated>
    ddir = tmp_path / "django-app"
    ddir.mkdir()
    (ddir / "manage.py").write_text("", encoding="utf-8")
    dspec = pr.resolve_preview_spec(ddir, "backend", {}, port_override=6104)
    assert dspec.auto_port and dspec.port == 6104 and "0.0.0.0:6104" in dspec.cmd

    # Maven Spring Boot：--server.port=<allocated> + SERVER_PORT env
    mdir = tmp_path / "maven-app"
    mdir.mkdir()
    (mdir / "pom.xml").write_text("<project/>", encoding="utf-8")
    (mdir / "mvnw").write_text("#!/bin/sh\n", encoding="utf-8")
    mspec = pr.resolve_preview_spec(mdir, "backend", {}, port_override=6105)
    assert mspec.auto_port and mspec.port == 6105
    assert "--server.port=6105" in mspec.cmd and mspec.env.get("SERVER_PORT") == "6105"

    # 自定义 preview_config：仍按自己的 port，忽略 port_override（auto_port=False）
    cspec = pr.resolve_preview_spec(
        vdir,
        "frontend",
        {"frontend": {"cmd": "pnpm dev --host 0.0.0.0 --port 4200", "port": 4200}},
        port_override=6110,
    )
    assert cspec.source == "system" and cspec.auto_port is False
    assert cspec.port == 4200 and "4200" in cspec.cmd

    # 端口分配跳过已占用集合与不可绑定端口
    picked = pr.allocate_free_port(6110, {6110, 6111})
    assert picked not in {6110, 6111} and pr._port_bindable(picked)


async def test_preview_manager_two_auto_frontends_get_distinct_ports(tmp_path, monkeypatch):
    """同一 runner 容器并发启动两个不同微调线程的自动识别前端预览：都成功且内部端口不同。"""
    from vega import preview_runner as pr

    # 假 pnpm：解析 vite 命令里的 --host/--port，把 PORT 传给我们的小 devserver（不依赖真实 node/pnpm）
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    fake_pm = fakebin / "pnpm"
    fake_pm.write_text(
        """#!/bin/sh
# 模拟 pnpm run dev --host 0.0.0.0 --port <N>
shift 2 || exit 2
[ "$1" = "--" ] && shift
while [ $# -gt 0 ]; do
  case "$1" in
    --port) export PORT="$2"; shift 2 ;;
    --host) shift 2 ;;
    *) shift ;;
  esac
done
exec python3 server.py
""",
        encoding="utf-8",
    )
    fake_pm.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fakebin}:{os.environ.get('PATH', '')}")

    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / "package.json").write_text(
        json.dumps({"scripts": {"dev": "node server.mjs"}, "devDependencies": {"vite": "^5"}}),
        encoding="utf-8",
    )
    (wt / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    (wt / "node_modules").mkdir()
    (wt / "server.py").write_text(
        """import http.server, os
port = int(os.environ["PORT"])
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(("ok:%d" % port).encode())
    def log_message(self, *a):
        pass
http.server.HTTPServer(("0.0.0.0", port), H).serve_forever()
""",
        encoding="utf-8",
    )

    mgr = pr.PreviewManager(tmp_path / "runner-home")
    a = b = None
    try:
        # 不同线程（同系统）并发起自动识别前端预览 → 各自分配空闲端口且都启动成功
        a, b = await asyncio.gather(
            mgr.start(thread_id=1001, system_id=1, kind="frontend", worktree=wt, system_preview_config={}),
            mgr.start(thread_id=1002, system_id=1, kind="frontend", worktree=wt, system_preview_config={}),
        )
        assert a["status"] == "running", a
        assert b["status"] == "running", b
        assert a["internal_port"] != b["internal_port"]
        assert f"--port {a['internal_port']}" in a["command"]
        assert f"--port {b['internal_port']}" in b["command"]
        assert a["config_source"] == "auto" and b["config_source"] == "auto"
        assert pr.port_in_use(a["internal_port"]) and pr.port_in_use(b["internal_port"])
        # 两个预览各自响应自身端口（确认真实起在两个不同端口）
        ra = httpx.get(f"http://127.0.0.1:{a['internal_port']}/", timeout=3, trust_env=False)
        rb = httpx.get(f"http://127.0.0.1:{b['internal_port']}/", timeout=3, trust_env=False)
        assert ra.status_code == 200 and ra.text == f"ok:{a['internal_port']}"
        assert rb.status_code == 200 and rb.text == f"ok:{b['internal_port']}"
    finally:
        await mgr.stop(thread_id=1001, system_id=1, kind="frontend")
        await mgr.stop(thread_id=1002, system_id=1, kind="frontend")
    await asyncio.sleep(0.6)
    if a:
        assert not pr.port_in_use(a["internal_port"])
    if b:
        assert not pr.port_in_use(b["internal_port"])


async def test_gateway_auth_headers_cookies_injection_and_no_leak():
    """preview_config 登录态：headers 注入、Cookie 合并（同名配置优先）、不覆盖 Host/X-Forwarded-*、不泄露给响应。"""
    from vega.preview_runner import parse_preview_auth

    class Handler(BaseHTTPRequestHandler):
        seen: list[dict] = []

        def log_message(self, *a):
            pass

        def do_GET(self):
            Handler.seen.append(
                {"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}}
            )
            body = b"<html><body><h1>Authed</h1></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    up_port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        token = ft.sign_preview_token(7, 3, 5, "frontend", web_origin="http://vega.test:8180")
        headers, cookies = parse_preview_auth(
            {
                "headers": {
                    "Authorization": "Bearer cfg-token",
                    "X-Token": "cfg-x",
                    "X-Dup": "one",
                },
                "cookies": "SESSION=raw-cookie; theme=dark",
            }
        )
        assert headers == {
            "Authorization": "Bearer cfg-token",
            "X-Token": "cfg-x",
            "X-Dup": "one",
        }
        assert cookies == {"SESSION": "raw-cookie", "theme": "dark"}
        # 即便库里已有非法旧配置，运行时也不能覆盖 Host/X-Forwarded-* 或拼 Cookie
        headers.update(
            {
                "Host": "evil.example",
                "X-Forwarded-Host": "evil.example",
                "X-Forwarded-Proto": "https",
                "Cookie": "HACKED=1",
            }
        )
        target = PreviewTarget(
            preview_id=1,
            thread_id=3,
            system_id=5,
            kind="frontend",
            internal_port=up_port,
            web_origin="http://vega.test:8180",
            token=token,
            auth_headers=headers,
            auth_cookies=cookies,
        )

        async def fake_resolve(port: int, tok: str):
            return target if tok == token else None

        app = create_gateway_app(
            18102,
            resolve=fake_resolve,
            upstream_override=lambda t: f"http://127.0.0.1:{up_port}",
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:18102") as c:
            r = await c.get(
                "/",
                headers={
                    "Cookie": f"theme=light; app=1; vega_preview={token}",
                    "Authorization": "Bearer browser-token",
                    "X-Dup": "browser",
                },
            )
            assert r.status_code == 200
            assert "Authed" in r.text
            # 登录态不会出现在返回给浏览器的页面或响应头
            assert "cfg-token" not in r.text and "raw-cookie" not in r.text
            for _hk, hv in r.headers.items():
                assert "cfg-token" not in hv and "raw-cookie" not in hv
        seen = Handler.seen[-1]["headers"]
        assert seen["authorization"] == "Bearer cfg-token"
        assert seen["x-token"] == "cfg-x"
        assert seen["x-dup"] == "one"
        assert seen["host"] == f"localhost:{up_port}"
        assert seen["x-forwarded-host"].startswith("127.0.0.1:")
        assert seen["x-forwarded-proto"] == "http"
        cookie = seen["cookie"]
        assert "app=1" in cookie and "SESSION=raw-cookie" in cookie and "theme=dark" in cookie
        assert "theme=light" not in cookie and "HACKED=1" not in cookie
        assert "vega_preview" not in cookie
    finally:
        srv.shutdown()


async def test_gateway_without_auth_config_preserves_behavior():
    """未配置 headers/cookies 时请求头行为不变：浏览器 Cookie 透传（仅去掉预览 cookie），无额外头。"""

    class Handler(BaseHTTPRequestHandler):
        seen: list[dict] = []

        def log_message(self, *a):
            pass

        def do_GET(self):
            Handler.seen.append({k.lower(): v for k, v in self.headers.items()})
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    up_port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        token = ft.sign_preview_token(7, 3, 5, "frontend", web_origin="http://vega.test:8180")
        target = PreviewTarget(
            preview_id=1,
            thread_id=3,
            system_id=5,
            kind="frontend",
            internal_port=up_port,
            web_origin="http://vega.test:8180",
            token=token,
        )

        async def fake_resolve(port: int, tok: str):
            return target if tok == token else None

        app = create_gateway_app(
            18104,
            resolve=fake_resolve,
            upstream_override=lambda t: f"http://127.0.0.1:{up_port}",
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:18104") as c:
            r = await c.get(
                "/api/data",
                headers={
                    "Cookie": f"app=1; vega_preview={token}",
                    "Authorization": "Bearer browser-token",
                },
            )
            assert r.status_code == 200 and r.json() == {"ok": True}
        seen = Handler.seen[-1]
        assert seen["authorization"] == "Bearer browser-token"
        assert "x-token" not in seen
        assert seen["cookie"] == "app=1"
        assert seen["host"] == f"localhost:{up_port}"
    finally:
        srv.shutdown()


async def test_gateway_db_resolution_loads_system_auth_config(db, seeded, monkeypatch):
    """默认 DB resolver：按预览 kind 取系统 preview_config 的 headers/cookies 注入上游，另一类配置不串用。"""
    import uvicorn

    settings = get_settings()
    monkeypatch.setattr(settings, "preview_runner_host", "127.0.0.1", raising=False)

    class Handler(BaseHTTPRequestHandler):
        seen: list[dict] = []

        def log_message(self, *a):
            pass

        def do_GET(self):
            Handler.seen.append({k.lower(): v for k, v in self.headers.items()})
            body = b"<html><body>db-auth</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    http_srv = HTTPServer(("127.0.0.1", 0), Handler)
    http_port = http_srv.server_address[1]
    threading.Thread(target=http_srv.serve_forever, daemon=True).start()

    project = await db.get(System, seeded["project"].id)
    project.preview_config = {
        "frontend": {
            "cmd": "pnpm dev",
            "port": 5173,
            "headers": {"X-Token": "db-front"},
            "cookies": {"SID": "front-cookie"},
        },
        "backend": {"headers": {"X-Token": "db-back"}},
    }
    person = await db.get(Person, seeded["person"].id)
    req = Requirement(
        system_id=project.id,
        code=f"REQ-FT-AUTH-{int(time.time() * 1000) % 100000}",
        title="网关 DB 登录态",
        status="claimed",
        claimant_id=person.id,
    )
    db.add(req)
    await db.flush()
    thread = FineTuneThread(requirement_id=req.id, title="gw-auth", status="active", created_by=person.id)
    db.add(thread)
    await db.flush()
    token = ft.sign_preview_token(person.id, thread.id, project.id, "frontend", web_origin="http://vega.test:8180")
    preview = FineTunePreview(
        thread_id=thread.id,
        system_id=project.id,
        kind="frontend",
        public_port=18179,
        internal_port=http_port,
        token_hash=ft.preview_token_hash(token),
        status="running",
        last_active_at=ft.utcnow(),
    )
    db.add(preview)
    await db.commit()

    config = uvicorn.Config(
        create_gateway_app(18179), host="127.0.0.1", port=0, log_level="warning", lifespan="off"
    )
    server = uvicorn.Server(config)
    asyncio.create_task(server.serve())
    for _ in range(100):
        if server.started and server.servers:
            break
        await asyncio.sleep(0.05)
    gw_port = server.servers[0].sockets[0].getsockname()[1]
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{gw_port}") as c:
            r = await c.get("/", headers={"Cookie": f"vega_preview={token}"})
            assert r.status_code == 200 and "db-auth" in r.text
        seen = Handler.seen[-1]
        assert seen["x-token"] == "db-front"
        assert "SID=front-cookie" in seen["cookie"]
        assert "db-back" not in seen["x-token"]
    finally:
        server.should_exit = True
        http_srv.shutdown()


async def test_gateway_websocket_auth_headers_cookies():
    """WebSocket 代理握手也带上配置的登录态：headers + 合并 Cookie，且不覆盖 Host/X-Forwarded-*。"""
    import uvicorn
    import websockets

    seen: list[dict[str, str]] = []

    async def echo(ws):
        hdrs = getattr(getattr(ws, "request", None), "headers", None)
        if hdrs is None:
            hdrs = getattr(ws, "request_headers", {}) or {}
        seen.append({k.lower(): v for k, v in dict(hdrs).items()})
        try:
            async for msg in ws:
                await ws.send("echo:" + str(msg))
        except Exception:
            pass

    ws_server = await websockets.serve(echo, "127.0.0.1", 0)
    ws_port = ws_server.sockets[0].getsockname()[1]
    token = ft.sign_preview_token(7, 3, 5, "frontend", web_origin="http://vega.test:8180")
    target = PreviewTarget(
        preview_id=1,
        thread_id=3,
        system_id=5,
        kind="frontend",
        internal_port=ws_port,
        web_origin="http://vega.test:8180",
        token=token,
        runner_host="127.0.0.1",
        auth_headers={"X-Token": "ws-tok", "Host": "evil.example", "X-Forwarded-Host": "evil.example"},
        auth_cookies={"WS_SESSION": "cfg"},
    )

    async def fake_resolve(port: int, tok: str):
        return target if tok == token else None

    config = uvicorn.Config(
        create_gateway_app(18180, resolve=fake_resolve),
        host="127.0.0.1",
        port=0,
        log_level="warning",
        lifespan="off",
    )
    server = uvicorn.Server(config)
    asyncio.create_task(server.serve())
    for _ in range(100):
        if server.started and server.servers:
            break
        await asyncio.sleep(0.05)
    gw_port = server.servers[0].sockets[0].getsockname()[1]
    try:
        async with websockets.connect(
            f"ws://127.0.0.1:{gw_port}/hmr?__vega_token={token}",
            additional_headers={"Cookie": "theme=light"},
        ) as ws:
            await ws.send("ping")
            got = await asyncio.wait_for(ws.recv(), timeout=3)
            assert got == "echo:ping"
        hs = seen[-1]
        assert hs["x-token"] == "ws-tok"
        assert "WS_SESSION=cfg" in hs["cookie"] and "theme=light" in hs["cookie"]
        assert hs["host"] == f"127.0.0.1:{ws_port}"
        assert hs["x-forwarded-host"] != "evil.example"
    finally:
        server.should_exit = True
        ws_server.close()
        await ws_server.wait_closed()


def test_preview_auth_config_parse_and_validate():
    """登录态配置解析/校验：缺省为空、字符串与对象两种 cookies 写法、非法类型给出明确错误。"""
    from vega.preview_runner import parse_preview_auth, preview_auth_for, validate_preview_config

    assert parse_preview_auth(None) == ({}, {})
    assert parse_preview_auth({"cmd": "pnpm dev", "port": 5173}) == ({}, {})
    assert parse_preview_auth({"headers": None, "cookies": None}) == ({}, {})
    assert parse_preview_auth({"headers": {"X-Token": "t"}, "cookies": {"SESSION": "s"}}) == (
        {"X-Token": "t"},
        {"SESSION": "s"},
    )
    assert parse_preview_auth({"cookies": "a=1; b=2"}) == ({}, {"a": "1", "b": "2"})

    bad_sections = [
        "not-an-object",
        {"headers": ["X"]},
        {"headers": {"Authorization": 123}},
        {"headers": {"X-Test": "a\r\nb"}},
        {"headers": {"Host": "evil"}},
        {"headers": {"x-forwarded-host": "evil"}},
        {"headers": {"X-Forwarded-Proto": "https"}},
        {"headers": {"Cookie": "a=1"}},
        {"headers": {"Bad Name": "x"}},
        {"cookies": 123},
        {"cookies": {"SESSION": 1}},
        {"cookies": {"SESSION": "a;b"}},
        {"cookies": {"SESSION": "a\r\nb"}},
        {"cookies": "no-equals"},
    ]
    for sec in bad_sections:
        with pytest.raises(ValueError):
            parse_preview_auth(sec)

    validate_preview_config(None)
    validate_preview_config(
        {"frontend": {"cmd": "pnpm dev", "headers": {"X-Token": "t"}, "cookies": "a=1"}}
    )
    with pytest.raises(ValueError, match="必须"):
        validate_preview_config({"frontend": "bad"})
    with pytest.raises(ValueError, match="Host"):
        validate_preview_config({"backend": {"headers": {"Host": "evil"}}})

    assert preview_auth_for({"frontend": {"headers": {"X-A": "1"}}}, "frontend")[0] == {"X-A": "1"}
    assert preview_auth_for({"frontend": {"headers": {"X-A": "1"}}}, "backend") == ({}, {})
    assert preview_auth_for(None, "frontend") == ({}, {})


async def test_system_preview_config_auth_validation_api(admin_client, seeded):
    """POST/PUT 系统时校验 preview_config 登录态字段，非法返回 400 且说明原因；合法可保存。"""
    sid = seeded["project"].id
    bad_cases = [
        ({"frontend": {"headers": {"Host": "evil"}}}, "Host"),
        ({"frontend": {"headers": {"Authorization": 123}}}, "字符串"),
        ({"frontend": {"cookies": 42}}, "cookies"),
        ({"frontend": "nope"}, "对象"),
    ]
    for cfg, needle in bad_cases:
        r = await admin_client.put(f"/api/systems/{sid}", json={"preview_config": cfg})
        assert r.status_code == 400, r.text
        assert needle in r.json()["detail"]

    good = {
        "frontend": {
            "cmd": "pnpm dev",
            "port": 5173,
            "health_path": "/",
            "headers": {"Authorization": "Bearer tok", "X-Token": "t"},
            "cookies": "SESSION=abc",
        },
        "backend": {"cmd": "uvicorn app.main:app --port 8000", "port": 8000, "cookies": {"SID": "b"}},
    }
    r = await admin_client.put(f"/api/systems/{sid}", json={"preview_config": good})
    assert r.status_code == 200, r.text
    assert r.json()["preview_config"] == good


async def test_preview_multi_system_selection_and_capability(admin_client, client, db, seeded, monkeypatch):
    """多系统线程：branches 标明系统名与可预览性；start 必须显式传 system_id 且拒绝后端系统。"""
    mr = _GitlabMock().install(monkeypatch)
    mr.set_mr(82, target_branch="master", source_branch="feature/fe", sha="s82")
    mr.set_mr(83, target_branch="master", source_branch="feature/be", sha="s83")
    req = await _make_req(client, db, seeded, "多系统预览")
    req_id = req.id
    fe = seeded["project"]
    be = System(
        group_id=seeded["group"].id,
        gitlab_project_id=fe.gitlab_project_id + 900,
        path="team/backend",
        name="backend-sys",
        code_prefix="TEST",
        default_branch="master",
        preview_config={"backend": {"cmd": "uvicorn app:app", "port": 8000}},
    )
    db.add(be)
    await db.flush()
    db.add(RequirementSystem(requirement_id=req_id, system_id=be.id))
    await db.commit()
    await _add_dev_task(db, req, fe, seeded["person"], branch="feature/fe", mr_iid=82)
    await _add_dev_task(db, req, be, seeded["person"], branch="feature/be", mr_iid=83)

    r = await client.post(
        f"/api/requirements/{req_id}/fine-tune/threads",
        json={"system_ids": [fe.id, be.id]},
    )
    assert r.status_code == 200, r.text
    tid = r.json()["id"]

    detail_r = await client.get(f"/api/requirements/{req_id}/fine-tune/threads/{tid}")
    assert detail_r.status_code == 200, detail_r.text
    by_sys = {b["system_id"]: b for b in detail_r.json()["branches"]}
    assert set(by_sys) == {fe.id, be.id}
    assert by_sys[fe.id]["system_name"] == fe.name
    assert by_sys[fe.id]["previewable"] is True
    assert by_sys[be.id]["system_name"] == be.name
    assert by_sys[be.id]["previewable"] is False
    assert "preview_config.frontend" in (by_sys[be.id]["preview_unavailable_reason"] or "")

    base = f"/api/requirements/{req_id}/fine-tune/threads/{tid}/preview"
    # 不属于线程的 system_id 明确 400
    r = await client.post(f"{base}/start", json={"kind": "frontend", "system_id": 999999})
    assert r.status_code == 400, r.text
    # 只配了 backend 的系统不允许启动前端预览，给出清晰原因
    r = await client.post(f"{base}/start", json={"kind": "frontend", "system_id": be.id})
    assert r.status_code == 409, r.text
    assert "frontend" in r.json()["detail"]

    # 选前端系统启动：preview 与 runner task 都带所选 system_id
    r = await client.post(f"{base}/start", json={"kind": "frontend", "system_id": fe.id})
    assert r.status_code == 200, r.text
    pv = r.json()
    assert pv["system_id"] == fe.id
    preview_row = await db.get(FineTunePreview, pv["id"])
    task = await db.get(RunnerTask, preview_row.runner_task_id)
    assert task.payload["system_id"] == fe.id

    # 停止另一个系统不会误停当前系统
    r = await client.post(f"{base}/stop", json={"kind": "frontend", "system_id": be.id})
    assert r.status_code == 200, r.text
    await db.refresh(preview_row)
    assert preview_row.status == "starting"

    r = await client.post(f"{base}/stop", json={"kind": "frontend", "system_id": fe.id})
    assert r.status_code == 200, r.text
    await db.refresh(preview_row)
    assert preview_row.status == "stopped"


async def test_preview_progress_failure_and_timeout_error_persisted(admin_client, client, db, seeded, monkeypatch):
    """启动进度事件落库/推送；失败错误与 starting 超时都落 failed + 可读 error，且不被旧结果覆盖。"""
    from datetime import timedelta

    from vega.models import RunnerNode, utcnow

    mr = _GitlabMock().install(monkeypatch)
    mr.set_mr(84, target_branch="master", sha="s84")
    req = await _make_req(client, db, seeded, "预览失败与超时")
    req_id = req.id
    project_id = seeded["project"].id
    await _add_dev_task(db, req, seeded["project"], seeded["person"], branch="feature/dev", mr_iid=84)
    r = await client.post(f"/api/requirements/{req_id}/fine-tune/threads", json={})
    tid = r.json()["id"]
    base = f"/api/requirements/{req_id}/fine-tune/threads/{tid}/preview"

    node_token = (await admin_client.post("/api/runner-nodes", json={"name": f"node-pv-prog-{tid}"})).json()["token"]
    node = await db.scalar(select(RunnerNode).where(RunnerNode.name == f"node-pv-prog-{tid}"))
    node_id = node.id

    async def claim(task_id: int) -> None:
        t = await db.get(RunnerTask, task_id)
        t.runner_id = node_id
        t.status = "running"
        await db.commit()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=__import__("vega.main", fromlist=["app"]).app),
        base_url="http://api.test",
        headers={"Authorization": f"Bearer {node_token}"},
    ) as rc:
        # 1) 进度事件：command/log_tail 落库，SSE 帧带同样信息
        r = await client.post(f"{base}/start", json={"kind": "frontend", "system_id": project_id})
        assert r.status_code == 200, r.text
        pid = r.json()["id"]
        pv = await db.get(FineTunePreview, pid)
        await claim(pv.runner_task_id)
        r = await rc.post(
            f"/api/runner/tasks/{pv.runner_task_id}/events",
            json={
                "events": [
                    {
                        "kind": "preview_progress",
                        "phase": "install",
                        "command": "pnpm install --prefer-offline --ignore-scripts",
                        "log_tail": "Progress: resolved 10, reused 3",
                    }
                ]
            },
        )
        assert r.status_code == 200, r.text
        db.expire_all()
        pv = await db.get(FineTunePreview, pid)
        await db.refresh(pv)
        assert pv.status == "starting"
        assert pv.command == "pnpm install --prefer-offline --ignore-scripts"
        assert "resolved 10" in (pv.log_tail or "")

        # 2) runner 上报依赖安装超时失败：可读 error 与日志落库，token 清空
        r = await rc.post(
            f"/api/runner/tasks/{pv.runner_task_id}/result",
            json={
                "status": "done",
                "data": {
                    "status": "failed",
                    "error": "依赖安装超时（300s）：pnpm install --prefer-offline --ignore-scripts",
                    "command": "pnpm install --prefer-offline --ignore-scripts",
                    "log_tail": "ERR_PNPM_FETCH_403 GET http://nexus.cisdigital.cn/...",
                },
            },
        )
        assert r.status_code == 200, r.text
        db.expire_all()
        pv = await db.get(FineTunePreview, pid)
        await db.refresh(pv)
        assert pv.status == "failed"
        assert "依赖安装超时" in (pv.error or "")
        assert "ERR_PNPM_FETCH_403" in (pv.log_tail or "")
        assert pv.token_hash is None and pv.token_enc is None

        detail_r = await client.get(f"/api/requirements/{req_id}/fine-tune/threads/{tid}")
        failed_pv = next(p for p in detail_r.json()["previews"] if p["id"] == pid)
        assert failed_pv["status"] == "failed" and "依赖安装超时" in (failed_pv["error"] or "")

        # 3) 再次启动后卡死超过 starting 超时：清扫落 failed + 可读 error，取消旧任务并补 stop
        r = await client.post(f"{base}/start", json={"kind": "frontend", "system_id": project_id})
        assert r.status_code == 200, r.text
        pid2 = r.json()["id"]
        pv2 = await db.get(FineTunePreview, pid2)
        await db.refresh(pv2)
        old_task_id = pv2.runner_task_id
        await claim(old_task_id)
        await db.refresh(pv2)
        pv2.last_active_at = utcnow() - timedelta(seconds=get_settings().preview_starting_timeout_s + 5)
        await db.commit()

        changed = await ft.preview_idle_sweep(db)
        assert changed >= 1
        db.expire_all()
        pv2 = await db.get(FineTunePreview, pid2)
        await db.refresh(pv2)
        assert pv2.status == "failed"
        assert "预览启动超时" in (pv2.error or "")
        old_task = await db.get(RunnerTask, old_task_id)
        await db.refresh(old_task)
        assert old_task.status == "cancelled"
        assert pv2.runner_task_id and pv2.runner_task_id != old_task_id
        stop_task = await db.get(RunnerTask, pv2.runner_task_id)
        await db.refresh(stop_task)
        assert stop_task.type == "preview_stop"

        # 4) 超时后的清理 stop 结果回来：保留 failed 与可读 error，不降级成 stopped
        await ft.finish_preview_task(db, stop_task, status="done", data={"status": "stopped"})
        db.expire_all()
        pv2 = await db.get(FineTunePreview, pid2)
        await db.refresh(pv2)
        assert pv2.status == "failed"
        assert "预览启动超时" in (pv2.error or "")
