"""工作台只显示实时工作的需求：任务全终态即退场，不再返回已毕业汇总。"""

from __future__ import annotations

import uuid
from datetime import timedelta

from conftest import login_as

from vega.jobs import MR_CLOSED_MARK
from vega.models import (
    DeployEvent,
    DevTask,
    MrReview,
    PlanMessage,
    PlanReview,
    PlanVersion,
    RunnerTask,
    Requirement,
    RequirementDoc,
    RequirementSystem,
    System,
    SystemOwner,
    utcnow,
)
from vega.routers.workbench import requirement_graduation, task_outcome


def test_graduation_rules():
    """merged 看 status=done（closed 靠哨兵文案区分）；failed 直接收尾。"""
    t = DevTask(status="failed")
    assert task_outcome(t, None) == "failed"
    t = DevTask(status="done")
    assert task_outcome(t, None) == "merged"
    t = DevTask(status="done", error=MR_CLOSED_MARK)
    assert task_outcome(t, None) == "closed"
    t = DevTask(status="running")
    assert task_outcome(t, None) is None
    t = DevTask(status="done", error=f"{MR_CLOSED_MARK}：标题变了也能识别")
    assert task_outcome(t, None) == "closed"

    assert requirement_graduation([]) is None  # 没有任务不毕业
    assert requirement_graduation(["merged", None]) is None  # 还有人没到终点
    assert requirement_graduation(["merged", "merged"]) == "done"
    assert requirement_graduation(["merged", "failed"]) == "failed"
    assert requirement_graduation(["merged", "closed"]) == "closed"


async def test_workbench_graduation_filter(client, db, seeded):
    """两个需求：一个全终态（退场不返回）、一个进行中（留在流程图）。"""
    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    pid, proj = seeded["project"].id, seeded["project"].id
    r1 = (
        await client.post("/api/requirements", json={"system_id": pid, "title": "毕业需求", "description": "d"})
    ).json()["id"]
    r2 = (
        await client.post("/api/requirements", json={"system_id": proj, "title": "在读需求", "description": "d"})
    ).json()["id"]
    # r3：没有定稿文档 → 还没进入跟踪流程
    await client.post("/api/requirements", json={"system_id": proj, "title": "未定稿需求", "description": "d"})

    # r1：两任务全 done（一个 merged 一个关闭）→ 收尾
    for err in (None, MR_CLOSED_MARK):
        db.add(DevTask(requirement_id=r1, code=f"TASK-A-{err}", status="done", creator_id=1, error=err))
    # r2：一个 done 一个 running → 在读
    db.add(DevTask(requirement_id=r2, code="TASK-B-1", status="done", creator_id=1))
    db.add(DevTask(requirement_id=r2, code="TASK-B-2", status="running", creator_id=1))
    # 工作台跟踪初态是需求定稿：r1/r2 有定稿文档，r3 没有
    for rid in (r1, r2):
        db.add(RequirementDoc(requirement_id=rid, filename="需求.md", version=1, is_final=True, content=b"x"))
    await db.commit()

    base = f"/api/workbench?system_id={proj}"
    d = (await client.get(base)).json()
    assert [r["id"] for r in d["requirements"]] == [r2]  # 收尾的退场，未定稿的不进场
    assert "graduated_summary" not in d  # 已毕业名册已下线
    assert "default_group_id" in d  # 登录人默认研发组（未入组为 None）


async def test_workbench_expert_attribution(client, db, seeded):
    """需求/方案专家从对话记录带出：只显示显式选择，未选为 None（不回退成员默认）。"""
    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    pid = seeded["project"].id
    rid = (
        await client.post("/api/requirements", json={"system_id": pid, "title": "专家", "description": "d"})
    ).json()["id"]
    await client.post(f"/api/requirements/{rid}/claim")
    db.add(RequirementDoc(requirement_id=rid, filename="需求.md", version=1, is_final=True, content=b"x"))
    await db.commit()

    base = {"system_id": pid}

    # 还没聊过 → 两个专家都为空
    row = next(r for r in (await client.get("/api/workbench", params=base)).json()["requirements"] if r["id"] == rid)
    assert row["doc_agent"] is None and row["plan_agent"] is None

    # 需求讨论没选专家 → 不显示（不回退认领人在组内的默认 agent）
    db.add(PlanMessage(requirement_id=rid, role="user", mode="requirement", content="写需求"))
    await db.commit()
    row = next(r for r in (await client.get("/api/workbench", params=base)).json()["requirements"] if r["id"] == rid)
    assert row["doc_agent"] is None
    assert row["plan_agent"] is None

    # 需求讨论显式选了 agent → 正常显示（agent-zhangsan → 张三）
    db.add(
        PlanMessage(requirement_id=rid, role="user", mode="requirement", agent_id="agent-zhangsan", content="换专家")
    )
    await db.commit()
    row = next(r for r in (await client.get("/api/workbench", params=base)).json()["requirements"] if r["id"] == rid)
    assert row["doc_agent"] == {"id": "agent-zhangsan", "name": "张三"}

    # 方案讨论显式选了没映射的 agent → 原样显示 id；后一条覆盖前一条
    for aid in ("agent-old", "agent-custom"):
        db.add(PlanMessage(requirement_id=rid, role="user", mode="plan", agent_id=aid, content="写方案"))
    await db.commit()
    row = next(r for r in (await client.get("/api/workbench", params=base)).json()["requirements"] if r["id"] == rid)
    assert row["plan_agent"] == {"id": "agent-custom", "name": "agent-custom"}
    assert row["doc_agent"] == {"id": "agent-zhangsan", "name": "张三"}


async def test_workbench_project_gates(client, db, seeded):
    """卡片必要信息 + 轨道裁剪依据：项目配置决定有无评审/自动合并，负责人名单给通知卡。"""
    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    proj = seeded["project"]
    proj.audit_prefixes = ["api/"]
    proj.auto_approve_prefixes = ["api/"]
    db.add(SystemOwner(system_id=proj.id, person_id=seeded["person"].id))
    rid = (
        await client.post("/api/requirements", json={"system_id": proj.id, "title": "配置", "description": "d"})
    ).json()["id"]
    db.add(RequirementDoc(requirement_id=rid, filename="需求.md", version=2, is_final=True, content=b"x"))
    db.add(PlanVersion(requirement_id=rid, version=3, content="方案", is_final=True))
    task = DevTask(requirement_id=rid, code="TASK-GATE-1", status="mr_created", creator_id=seeded["person"].id, mr_iid=9)
    db.add(task)
    await db.flush()
    db.add(
        MrReview(system_id=proj.id, group_id=proj.group_id, mr_iid=9, head_sha="a" * 40, verdict="approve")
    )
    await db.commit()

    row = next(
        r
        for r in (await client.get("/api/workbench", params={"system_id": proj.id})).json()["requirements"]
        if r["id"] == rid
    )
    assert row["doc"]["version"] == 2 and row["doc"]["filename"] == "需求.md"
    assert row["plan"]["version"] == 3
    # 每张卡都要有时间：SQLite 读回 naive UTC，_iso 补上 +00:00 供前端转本地时区
    assert row["created_at"] and row["doc"]["time"] and row["plan"]["time"]
    assert row["tasks"][0]["created_at"].endswith("+00:00")
    assert row["tasks"][0]["mr"]["created_at"].endswith("+00:00")
    assert row["review_on"] is True and row["merge_on"] is True
    assert row["owners"] == [seeded["person"].name]
    # 单仓兼容：systems 只有主仓，task 补 system_id/system_name，顶层字段不变
    assert [s["id"] for s in row["systems"]] == [proj.id]
    assert row["systems"][0]["name"] == "repo"
    assert row["systems"][0]["role"] == "primary"
    assert row["systems"][0]["review_on"] is True and row["systems"][0]["merge_on"] is True
    assert row["systems"][0]["deploy_on"] is False and row["systems"][0]["deploy"] is None
    assert row["tasks"][0]["system_id"] == proj.id
    assert row["tasks"][0]["system_name"] == "repo"


async def test_workbench_deploy_scoped_to_requirement(client, db, seeded):
    """部署状态按需求作用域：未上线/合并前的部署事件不能污染当前需求。"""
    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    proj = seeded["project"]
    proj.deploy_env_map = [{"gitlab": "test", "qa": "测试环境"}]
    now = utcnow()
    person_id = seeded["person"].id

    def add_req(tag: str, status: str) -> Requirement:
        req = Requirement(
            system_id=proj.id,
            code=f"REQ-{tag}-{uuid.uuid4().hex[:6]}",
            title=f"部署作用域 {tag}",
            status=status,
            req_type="requirement",
            claimant_id=person_id,
        )
        db.add(req)
        return req

    # r1：两个任务都在评审中，系统里有昨天的部署事件 → 不能显示 deploy
    r1 = add_req("WIP", "confirmed")
    # r2：已上线且部署晚于最后一次合入 → 显示最新部署
    r2 = add_req("DEPLOYED", "online")
    # r3：已上线但合入晚于部署 → 不显示（等下一次部署）
    r3 = add_req("LATE", "online")
    await db.flush()
    for req in (r1, r2, r3):
        db.add(RequirementDoc(requirement_id=req.id, filename="需求.md", version=1, is_final=True, content=b"x"))
    db.add_all(
        [
            DevTask(requirement_id=r1.id, code=f"T-{uuid.uuid4().hex[:6]}", status="mr_created", mr_iid=1, creator_id=person_id),
            DevTask(requirement_id=r1.id, code=f"T-{uuid.uuid4().hex[:6]}", status="mr_created", mr_iid=2, creator_id=person_id),
            DevTask(
                requirement_id=r2.id,
                code=f"T-{uuid.uuid4().hex[:6]}",
                status="done",
                creator_id=person_id,
                merged_at=now - timedelta(hours=1),
            ),
            DevTask(requirement_id=r2.id, code=f"T-{uuid.uuid4().hex[:6]}", status="running", creator_id=person_id),
            DevTask(
                requirement_id=r3.id,
                code=f"T-{uuid.uuid4().hex[:6]}",
                status="done",
                creator_id=person_id,
                merged_at=now - timedelta(minutes=10),
            ),
            DevTask(requirement_id=r3.id, code=f"T-{uuid.uuid4().hex[:6]}", status="running", creator_id=person_id),
            DeployEvent(
                system_id=proj.id,
                gitlab_project_id=proj.gitlab_project_id,
                environment="old",
                sha="oldsha",
                status="success",
                deployed_at=now - timedelta(days=1),
            ),
            DeployEvent(
                system_id=proj.id,
                gitlab_project_id=proj.gitlab_project_id,
                environment="test",
                sha="newsha",
                status="success",
                deployed_at=now - timedelta(minutes=30),
            ),
        ]
    )
    await db.commit()

    rows = {
        r["id"]: r
        for r in (await client.get("/api/workbench", params={"system_id": proj.id})).json()["requirements"]
    }
    assert rows[r1.id]["deploy"] is None
    assert rows[r2.id]["deploy"]["environment"] == "test"
    assert rows[r2.id]["deploy"]["sha"] == "newsha"
    assert rows[r3.id]["deploy"] is None


async def test_workbench_multi_repo_systems_tasks_and_deploys(client, db, seeded):
    """多仓需求：systems 去重列出全部关联仓，任务/MR/评审/CI/部署按自己的系统归属。"""
    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    proj = seeded["project"]
    proj.audit_prefixes = ["api/"]
    proj.auto_approve_prefixes = ["api/"]
    proj.deploy_env_map = [{"gitlab": "prod-a", "qa": "环境A"}]
    svc = System(
        group_id=seeded["group"].id,
        gitlab_project_id=proj.gitlab_project_id + 1,
        path="team/svc-repo",
        name="svc-repo",
        code_prefix="SVC",
        default_branch="main",
        mr_target_branch="main",
        audit_prefixes=["api/"],
        auto_approve_prefixes=["api/"],
        deploy_env_map=[{"gitlab": "prod-b", "qa": "环境B"}],
    )
    db.add(svc)
    await db.flush()
    db.add_all(
        [
            SystemOwner(system_id=proj.id, person_id=seeded["person"].id),
            SystemOwner(system_id=svc.id, person_id=seeded["person"].id),
        ]
    )

    now = utcnow()
    person_id = seeded["person"].id
    req = Requirement(
        system_id=proj.id,
        code=f"REQ-MULTI-{uuid.uuid4().hex[:6]}",
        title="双仓需求",
        status="online",
        req_type="requirement",
        claimant_id=person_id,
    )
    db.add(req)
    await db.flush()
    db.add(RequirementDoc(requirement_id=req.id, filename="需求.md", version=1, is_final=True, content=b"x"))
    db.add_all(
        [
            RequirementSystem(requirement_id=req.id, system_id=proj.id, role="primary"),
            RequirementSystem(requirement_id=req.id, system_id=svc.id, role="related"),
        ]
    )
    primary_task = DevTask(
        requirement_id=req.id,
        system_id=proj.id,
        code=f"T-PRI-{uuid.uuid4().hex[:6]}",
        title="主仓任务",
        status="done",
        creator_id=person_id,
        mr_iid=101,
        merged_at=now - timedelta(hours=1),
    )
    related_task = DevTask(
        requirement_id=req.id,
        system_id=svc.id,
        code=f"T-REL-{uuid.uuid4().hex[:6]}",
        title="关联仓任务",
        status="mr_created",
        creator_id=person_id,
        mr_iid=202,
    )
    db.add_all([primary_task, related_task])
    await db.flush()
    db.add_all(
        [
            MrReview(
                system_id=proj.id,
                group_id=proj.group_id,
                mr_iid=101,
                head_sha="1" * 40,
                verdict="approve",
                gate="",
                pipeline_url="http://ci/primary",
                flow_state="merged",
            ),
            MrReview(
                system_id=svc.id,
                group_id=proj.group_id,
                mr_iid=202,
                head_sha="2" * 40,
                verdict="modify",
                gate="ci:failed",
                pipeline_url="http://ci/related",
                flow_state="",
            ),
            DeployEvent(
                system_id=proj.id,
                gitlab_project_id=proj.gitlab_project_id,
                environment="prod-a",
                sha="sha-a",
                status="success",
                deployed_at=now - timedelta(minutes=20),
            ),
            DeployEvent(
                system_id=svc.id,
                gitlab_project_id=svc.gitlab_project_id,
                environment="prod-b",
                sha="sha-b",
                status="success",
                deployed_at=now - timedelta(minutes=10),
            ),
        ]
    )
    await db.commit()

    row = next(
        r
        for r in (await client.get("/api/workbench", params={"system_id": proj.id})).json()["requirements"]
        if r["id"] == req.id
    )
    # systems 主仓在前、关联仓在后，各自的开关/负责人/部署事件都要在
    assert [s["id"] for s in row["systems"]] == [proj.id, svc.id]
    assert [s["name"] for s in row["systems"]] == ["repo", "svc-repo"]
    assert [s["role"] for s in row["systems"]] == ["primary", "related"]
    assert all(s["review_on"] and s["merge_on"] and s["deploy_on"] for s in row["systems"])
    assert row["systems"][1]["owners"] == [seeded["person"].name]
    assert row["systems"][0]["deploy"]["environment"] == "prod-a"
    assert row["systems"][0]["deploy"]["sha"] == "sha-a"
    assert row["systems"][1]["deploy"]["environment"] == "prod-b"
    assert row["systems"][1]["deploy"]["sha"] == "sha-b"
    assert row["systems"][1]["deploy"]["at"].endswith("+00:00")
    # 顶层字段保持兼容：主仓信息 + 全需求最新部署
    assert row["system_id"] == proj.id and row["system_name"] == "repo"
    assert row["review_on"] is True and row["merge_on"] is True and row["deploy_on"] is True
    assert row["owners"] == [seeded["person"].name]
    assert row["deploy"]["environment"] == "prod-b" and row["deploy"]["sha"] == "sha-b"

    by_system = {t["system_id"]: t for t in row["tasks"]}
    assert set(by_system) == {proj.id, svc.id}
    assert by_system[proj.id]["system_name"] == "repo"
    assert by_system[svc.id]["system_name"] == "svc-repo"
    # 两个 MR 的评审/CI 按任务自己的仓库查，不能串
    assert by_system[proj.id]["mr"]["verdict"] == "approve"
    assert by_system[proj.id]["mr"]["gate"] == ""
    assert by_system[proj.id]["mr"]["pipeline_url"] == "http://ci/primary"
    assert by_system[svc.id]["mr"]["verdict"] == "modify"
    assert by_system[svc.id]["mr"]["gate"] == "ci:failed"
    assert by_system[svc.id]["mr"]["pipeline_url"] == "http://ci/related"
    assert by_system[svc.id]["mr"]["target_branch"] == "main"


async def test_workbench_multi_repo_deploy_gate_is_per_system(client, db, seeded):
    """两仓合入/部署时间错开：先合入仓的部署不能被后合入仓的合入时间拖掉。"""
    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    proj = seeded["project"]
    proj.deploy_env_map = [{"gitlab": "prod-a", "qa": "环境A"}]
    svc = System(
        group_id=seeded["group"].id,
        gitlab_project_id=proj.gitlab_project_id + 1,
        path="team/svc-repo",
        name="svc-repo",
        code_prefix="SVC",
        default_branch="main",
        mr_target_branch="main",
        deploy_env_map=[{"gitlab": "prod-b", "qa": "环境B"}],
    )
    db.add(svc)
    await db.flush()

    now = utcnow()
    person_id = seeded["person"].id
    req = Requirement(
        system_id=proj.id,
        code=f"REQ-STAGGER-{uuid.uuid4().hex[:6]}",
        title="双仓错峰合入部署",
        status="online",
        req_type="requirement",
        claimant_id=person_id,
    )
    db.add(req)
    await db.flush()
    db.add(RequirementDoc(requirement_id=req.id, filename="需求.md", version=1, is_final=True, content=b"x"))
    db.add_all(
        [
            RequirementSystem(requirement_id=req.id, system_id=proj.id, role="primary"),
            RequirementSystem(requirement_id=req.id, system_id=svc.id, role="related"),
        ]
    )
    db.add_all(
        [
            # 主仓 3 小时前合入、2 小时前部署（早于关联仓 30 分钟前的合入）
            DevTask(
                requirement_id=req.id,
                system_id=proj.id,
                code=f"T-PRI-{uuid.uuid4().hex[:6]}",
                status="done",
                creator_id=person_id,
                merged_at=now - timedelta(hours=3),
            ),
            # 关联仓稍后才合入并部署
            DevTask(
                requirement_id=req.id,
                system_id=svc.id,
                code=f"T-REL-{uuid.uuid4().hex[:6]}",
                status="done",
                creator_id=person_id,
                merged_at=now - timedelta(minutes=30),
            ),
            # 留着未终态任务，避免需求毕业退场
            DevTask(
                requirement_id=req.id,
                system_id=svc.id,
                code=f"T-OPEN-{uuid.uuid4().hex[:6]}",
                status="running",
                creator_id=person_id,
            ),
            DeployEvent(
                system_id=proj.id,
                gitlab_project_id=proj.gitlab_project_id,
                environment="prod-a",
                sha="sha-a",
                status="success",
                deployed_at=now - timedelta(hours=2),
            ),
            DeployEvent(
                system_id=svc.id,
                gitlab_project_id=svc.gitlab_project_id,
                environment="prod-b",
                sha="sha-b",
                status="success",
                deployed_at=now - timedelta(minutes=10),
            ),
        ]
    )
    await db.commit()

    row = next(
        r
        for r in (await client.get("/api/workbench", params={"system_id": proj.id})).json()["requirements"]
        if r["id"] == req.id
    )
    by_system = {s["id"]: s for s in row["systems"]}
    # 先合入仓的部署按自己的合入门槛保留，不被后合入仓拖成 null
    assert by_system[proj.id]["deploy"]["environment"] == "prod-a"
    assert by_system[proj.id]["deploy"]["sha"] == "sha-a"
    assert by_system[svc.id]["deploy"]["environment"] == "prod-b"
    assert by_system[svc.id]["deploy"]["sha"] == "sha-b"
    assert row["deploy"]["sha"] == "sha-b"


async def test_workbench_rework_serialization(client, db, seeded):
    """返工轮次：rework_round>0 一律输出 rework（state 可空），返工任务的空 system_id 归到主仓。"""
    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    proj = seeded["project"]
    person_id = seeded["person"].id
    running = Requirement(
        system_id=proj.id,
        code=f"REQ-RW-{uuid.uuid4().hex[:6]}",
        title="返工开发中",
        status="confirmed",
        req_type="requirement",
        claimant_id=person_id,
        rework_round=1,
        rework_state=None,
    )
    planning = Requirement(
        system_id=proj.id,
        code=f"REQ-RWP-{uuid.uuid4().hex[:6]}",
        title="返工修订中",
        status="confirmed",
        req_type="requirement",
        claimant_id=person_id,
        rework_round=2,
        rework_state="planning",
    )
    normal = Requirement(
        system_id=proj.id,
        code=f"REQ-N-{uuid.uuid4().hex[:6]}",
        title="未返工",
        status="confirmed",
        req_type="requirement",
        claimant_id=person_id,
    )
    db.add_all([running, planning, normal])
    await db.flush()
    for r in (running, planning, normal):
        db.add(RequirementDoc(requirement_id=r.id, filename="需求.md", version=1, is_final=True, content=b"x"))
    db.add(
        DevTask(
            requirement_id=running.id,
            system_id=None,
            code=f"T-RW-{uuid.uuid4().hex[:6]}",
            status="running",
            creator_id=person_id,
            rework_round=1,
        )
    )
    await db.commit()

    rows = {
        r["id"]: r
        for r in (await client.get("/api/workbench", params={"system_id": proj.id})).json()["requirements"]
    }
    assert rows[running.id]["rework"] == {"round": 1, "state": None}
    rw_task = next(t for t in rows[running.id]["tasks"] if t["rework_round"] == 1)
    assert rw_task["system_id"] == proj.id and rw_task["system_name"] == proj.name
    assert rows[planning.id]["rework"] == {"round": 2, "state": "planning"}
    assert rows[normal.id]["rework"] is None


async def test_workbench_plan_reviews_all(client, db, seeded):
    """工作台需求带全部方案评审（id desc）：blockers 取 blocker_count，mode 取任务 payload，version 取方案版本。"""
    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    proj = seeded["project"]
    person_id = seeded["person"].id
    req = Requirement(
        system_id=proj.id,
        code=f"REQ-PR-{uuid.uuid4().hex[:6]}",
        title="方案评审里程碑",
        status="claimed",
        req_type="requirement",
        claimant_id=person_id,
    )
    other = Requirement(
        system_id=proj.id,
        code=f"REQ-PNR-{uuid.uuid4().hex[:6]}",
        title="无评审",
        status="claimed",
        req_type="requirement",
        claimant_id=person_id,
    )
    db.add_all([req, other])
    await db.flush()
    for r in (req, other):
        db.add(RequirementDoc(requirement_id=r.id, filename="需求.md", version=1, is_final=True, content=b"x"))
    db.add(DevTask(requirement_id=req.id, code=f"T-PR-{uuid.uuid4().hex[:6]}", status="running", creator_id=person_id))
    pv1 = PlanVersion(requirement_id=req.id, version=1, content="v1")
    pv2 = PlanVersion(requirement_id=req.id, version=2, content="v2")
    db.add_all([pv1, pv2])
    await db.flush()
    egm_task = RunnerTask(type="egm_review", payload={"review_mode": "egm"}, requirement_id=req.id)
    light_task = RunnerTask(type="egm_review", payload={}, requirement_id=req.id)
    db.add_all([egm_task, light_task])
    await db.flush()
    reviews = [
        PlanReview(
            requirement_id=req.id,
            plan_version_id=pv1.id,
            runner_task_id=None,
            status="done",
            findings=[{"severity": "Blocker", "title": "old"}],
        ),
        PlanReview(
            requirement_id=req.id,
            plan_version_id=pv1.id,
            runner_task_id=light_task.id,
            status="done",
            findings=[{"severity": "Blocker", "title": "b1"}],
        ),
        PlanReview(
            requirement_id=req.id,
            plan_version_id=pv2.id,
            runner_task_id=egm_task.id,
            status="running",
            findings=[],
        ),
        PlanReview(
            requirement_id=req.id,
            plan_version_id=pv2.id,
            runner_task_id=None,
            status="incomplete",
            findings=[],
        ),
    ]
    db.add_all(reviews)
    await db.commit()

    rows = {
        r["id"]: r
        for r in (await client.get("/api/workbench", params={"system_id": proj.id})).json()["requirements"]
    }
    got = rows[req.id]["plan_reviews"]
    assert len(got) == 4  # 返回全部评审，id desc
    assert [r["id"] for r in got] == [r.id for r in reversed(reviews)]
    latest, running, blocker, oldest = got
    assert latest["status"] == "incomplete" and latest["version"] == 2 and latest["mode"] == "light"
    assert running["status"] == "running" and running["mode"] == "egm" and running["blockers"] == 0
    assert blocker["status"] == "done" and blocker["plan_version_id"] == pv1.id
    assert blocker["version"] == 1 and blocker["blockers"] == 1 and blocker["mode"] == "light"
    assert blocker["created_at"]
    assert oldest["status"] == "done" and oldest["blockers"] == 1
    assert rows[other.id]["plan_reviews"] == []
