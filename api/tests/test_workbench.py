"""工作台只显示实时工作的需求：任务全终态即退场，不再返回已毕业汇总。"""

from __future__ import annotations

import uuid
from datetime import timedelta

from conftest import login_as

from vega.jobs import MR_CLOSED_MARK
from vega.models import (
    DeployEvent,
    DevGroup,
    DevTask,
    GitlabEvent,
    MrReview,
    NotifyLog,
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
    assert rows[r2.id]["deploy"]["mapped"] is True
    assert rows[r3.id]["deploy"] is None


async def test_workbench_unmapped_deploy_event_is_visible_with_hint(client, db, seeded):
    """未配置 deploy_env_map 时，命中的部署事件不能静默隐藏：仍出部署节点并标记 mapped=false。"""
    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    proj = seeded["project"]
    proj.deploy_env_map = []
    now = utcnow()
    person_id = seeded["person"].id
    req = Requirement(
        system_id=proj.id,
        code=f"REQ-UNMAPPED-{uuid.uuid4().hex[:6]}",
        title="未映射环境部署",
        status="online",
        req_type="requirement",
        claimant_id=person_id,
    )
    db.add(req)
    await db.flush()
    db.add(RequirementDoc(requirement_id=req.id, filename="需求.md", version=1, is_final=True, content=b"x"))
    db.add_all(
        [
            DevTask(
                requirement_id=req.id,
                code=f"T-UNMAPPED-{uuid.uuid4().hex[:6]}",
                status="done",
                creator_id=person_id,
                merged_at=now - timedelta(hours=1),
            ),
            DevTask(
                requirement_id=req.id,
                code=f"T-OPEN-{uuid.uuid4().hex[:6]}",
                status="running",
                creator_id=person_id,
            ),
            DeployEvent(
                system_id=proj.id,
                gitlab_project_id=proj.gitlab_project_id,
                environment="nightly",
                sha="unmapped-sha",
                status="success",
                deployed_at=now - timedelta(minutes=10),
            ),
        ]
    )
    await db.commit()

    rows = {
        r["id"]: r
        for r in (await client.get("/api/workbench", params={"system_id": proj.id})).json()["requirements"]
    }
    row = rows[req.id]
    assert row["deploy_on"] is True
    assert row["deploy"]["environment"] == "nightly"
    assert row["deploy"]["mapped"] is False
    assert row["systems"][0]["deploy_on"] is True
    assert row["systems"][0]["deploy"]["mapped"] is False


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


async def test_workbench_multi_repo_only_one_system_deployed(client, db, seeded):
    """需求34场景：两仓任务都已合并，只有后一个关联仓有部署事件；未部署仓 deploy 必须为 null，
    顶层 deploy 只作单仓兼容汇总（前端多仓行不能拿它回退到未部署仓）。"""
    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    proj = seeded["project"]
    proj.audit_prefixes = ["api/"]
    proj.auto_approve_prefixes = ["api/"]
    proj.deploy_env_map = [{"gitlab": "nightly", "qa": "夜间环境"}]
    svc = System(
        group_id=seeded["group"].id,
        gitlab_project_id=proj.gitlab_project_id + 1,
        path="team/fe-repo",
        name="fe-repo",
        code_prefix="FE",
        default_branch="main",
        mr_target_branch="main",
        audit_prefixes=["web/"],
        auto_approve_prefixes=["web/"],
        deploy_env_map=[{"gitlab": "nightly", "qa": "夜间环境"}],
    )
    db.add(svc)
    await db.flush()

    now = utcnow()
    person_id = seeded["person"].id
    req = Requirement(
        system_id=proj.id,
        code=f"REQ-ONE-DEPLOY-{uuid.uuid4().hex[:6]}",
        title="双仓仅一仓有部署",
        status="confirmed",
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
            DevTask(
                requirement_id=req.id,
                system_id=proj.id,
                code=f"T-APP-{uuid.uuid4().hex[:6]}",
                status="done",
                creator_id=person_id,
                mr_iid=103,
                merged_at=now - timedelta(hours=2),
            ),
            DevTask(
                requirement_id=req.id,
                system_id=svc.id,
                code=f"T-FE-{uuid.uuid4().hex[:6]}",
                status="done",
                creator_id=person_id,
                mr_iid=261,
                merged_at=now - timedelta(hours=1),
            ),
            DeployEvent(
                system_id=proj.id,
                gitlab_project_id=proj.gitlab_project_id,
                environment="nightly",
                sha="5e290d1",
                status="success",
                deployed_at=now - timedelta(minutes=30),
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
    assert [s["id"] for s in row["systems"]] == [proj.id, svc.id]
    assert all(s["deploy_on"] for s in row["systems"])
    assert by_system[proj.id]["deploy"]["environment"] == "nightly"
    assert by_system[proj.id]["deploy"]["sha"] == "5e290d1"
    # 关联仓没有部署事件：即使顶层汇总有后端部署，该仓自己的 deploy 必须为空
    assert by_system[svc.id]["deploy"] is None
    # 顶层字段是任一仓最新部署的汇总（单仓兼容 / Bug 反馈来源），不是给多仓行回退用的
    assert row["deploy"]["sha"] == "5e290d1"
    by_task_system = {t["system_id"]: t for t in row["tasks"]}
    assert by_task_system[proj.id]["outcome"] == "merged"
    assert by_task_system[svc.id]["outcome"] == "merged"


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


async def test_workbench_stage_card_fields(client, db, seeded):
    """阶段卡专属字段：CI/合并/耗时/通知/Bug 来源/方案字数/QA 汇总，缺数据留空不编造。"""
    from sqlalchemy import text

    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    proj = seeded["project"]
    proj.deploy_env_map = [{"gitlab": "test", "qa": "测试环境"}]
    group = seeded["group"]
    person_id = seeded["person"].id
    uid = uuid.uuid4().hex[:6]
    code = f"REQ-SC-{uid}"
    task_merged_code = f"TASK-M-{uid}"
    task_failed_code = f"TASK-C-{uid}"

    req = Requirement(
        system_id=proj.id,
        code=code,
        title="阶段卡字段",
        status="claimed",
        req_type="requirement",
        claimant_id=person_id,
    )
    parent = Requirement(
        system_id=proj.id,
        code=f"REQ-P-{uid}",
        title="父需求",
        status="online",
        req_type="requirement",
        claimant_id=person_id,
    )
    bug = Requirement(
        system_id=proj.id,
        code=f"REQ-B-{uid}",
        title="Bug 标题",
        description="线上登录失败，点击无响应",
        status="claimed",
        req_type="bug",
        bug_round=2,
        claimant_id=person_id,
    )
    db.add_all([req, parent, bug])
    await db.flush()
    bug.parent_requirement_id = parent.id
    for r in (req, parent, bug):
        db.add(RequirementDoc(requirement_id=r.id, filename="需求.md", version=1, is_final=True, content=b"x"))
    db.add(PlanVersion(requirement_id=req.id, version=2, content="一二三四五", is_final=True))
    review = PlanReview(requirement_id=req.id, status="done", findings=[])
    db.add(review)
    base = utcnow()
    merged_task = DevTask(
        requirement_id=req.id,
        code=task_merged_code,
        title="已合并任务",
        status="done",
        creator_id=person_id,
        branch="feat/merged",
        mr_iid=41,
        mr_url="http://gitlab.test/mr/41",
        am_agent_id="agent-zhangsan",
        merged_at=base,
    )
    failed_task = DevTask(
        requirement_id=req.id,
        code=task_failed_code,
        title="CI 失败任务",
        status="running",
        creator_id=person_id,
        branch="feat/ci",
        mr_iid=42,
        mr_url="http://gitlab.test/mr/42",
    )
    parent_task = DevTask(
        requirement_id=parent.id,
        code=f"TASK-P-{uid}",
        status="done",
        creator_id=person_id,
        mr_iid=43,
        merged_at=base - timedelta(hours=3),
    )
    db.add_all([merged_task, failed_task, parent_task])
    await db.flush()
    db.add_all(
        [
            MrReview(
                system_id=proj.id,
                group_id=proj.group_id,
                mr_iid=41,
                head_sha="a" * 40,
                title="已合并 MR",
                verdict="approve",
                summary="没有阻塞问题",
                issues=[{"severity": "high"}, {"severity": "low"}, {"severity": "critical"}],
                pipeline_url="http://gitlab.test/p/41",
                flow_state="merged",
                target_branch="master",
                gate="",
            ),
            MrReview(
                system_id=proj.id,
                group_id=proj.group_id,
                mr_iid=42,
                head_sha="b" * 40,
                title="CI 失败 MR",
                verdict="approve",
                summary="需要修改",
                issues=[{"severity": "high"}],
                pipeline_url="http://gitlab.test/p/42",
                gate="ci:failed",
                target_branch="master",
            ),
            MrReview(
                system_id=proj.id,
                group_id=proj.group_id,
                mr_iid=43,
                head_sha="d" * 40,
                verdict="approve",
                flow_state="merged",
                gate="",
            ),
            RunnerTask(
                type="dev_task",
                payload={},
                dev_task_id=merged_task.id,
                status="done",
                claimed_at=base - timedelta(minutes=10),
                finished_at=base,
            ),
            RunnerTask(
                type="dev_task",
                payload={},
                dev_task_id=failed_task.id,
                status="running",
                claimed_at=base - timedelta(minutes=5),
            ),
            DeployEvent(
                system_id=proj.id,
                gitlab_project_id=proj.gitlab_project_id,
                environment="test",
                ref="master",
                sha="e" * 40,
                status="success",
                deployed_at=base - timedelta(hours=1),
            ),
            NotifyLog(
                group_id=group.id,
                project_id=proj.id,
                content=f"✅ 任务 {task_merged_code} 已上线：MR !41\n需求 {code}《阶段卡字段》",
                reason="mr_merged",
                ok=True,
            ),
            GitlabEvent(
                group_id=group.id,
                event_type="Merge Request Hook",
                payload={
                    "project": {"id": proj.gitlab_project_id},
                    "object_attributes": {"iid": 41, "merge_commit_sha": "c" * 40},
                },
                handled_at=utcnow(),
            ),
            GitlabEvent(
                group_id=group.id,
                event_type="Pipeline Hook",
                payload={
                    "project": {"id": proj.gitlab_project_id},
                    "object_attributes": {
                        "id": 77,
                        "sha": "a" * 40,
                        "status": "success",
                        "url": "http://gitlab.test/p/41",
                        "duration": 12.5,
                        "updated_at": "2026-12-23T01:02:03Z",
                    },
                    "builds": [],
                },
                handled_at=utcnow(),
            ),
            GitlabEvent(
                group_id=group.id,
                event_type="Pipeline Hook",
                payload={
                    "project": {"id": proj.gitlab_project_id},
                    "object_attributes": {
                        "id": 78,
                        "sha": "b" * 40,
                        "status": "failed",
                        "name": "verify",
                        "url": "http://gitlab.test/p/42",
                        "duration": 300,
                        "updated_at": 1797990000,
                    },
                    "builds": [
                        {"name": "unit-test", "stage": "test", "status": "failed", "allow_failure": False},
                        {"name": "lint-optional", "stage": "lint", "status": "failed", "allow_failure": True},
                    ],
                },
                handled_at=utcnow(),
            ),
        ]
    )
    await db.commit()

    # QA 表与 vega 同库；SQLite 测试库按需建最小列验证聚合口径
    await db.execute(text("CREATE TABLE IF NOT EXISTS qa_test_tasks (id TEXT, requirement_id INTEGER)"))
    await db.execute(
        text(
            "CREATE TABLE IF NOT EXISTS qa_run_batches "
            "(id TEXT, task_id TEXT, environment_name TEXT, created_at TEXT)"
        )
    )
    await db.execute(
        text(
            "CREATE TABLE IF NOT EXISTS qa_runs "
            "(id TEXT, batch_id TEXT, status TEXT, total INTEGER, passed INTEGER, failed INTEGER, "
            "failure_kind TEXT, started_at TEXT, ended_at TEXT)"
        )
    )
    await db.execute(text("CREATE TABLE IF NOT EXISTS qa_task_cases (id TEXT, task_id TEXT)"))
    await db.execute(
        text("INSERT INTO qa_test_tasks (id, requirement_id) VALUES (:id, :rid)"),
        {"id": f"tt-{uid}", "rid": req.id},
    )
    await db.execute(
        text(
            "INSERT INTO qa_run_batches (id, task_id, environment_name, created_at) "
            "VALUES (:id, :tid, :env, :created)"
        ),
        {"id": f"b-{uid}", "tid": f"tt-{uid}", "env": "测试环境", "created": "2026-12-23 02:00:00"},
    )
    await db.execute(
        text(
            "INSERT INTO qa_runs (id, batch_id, status, total, passed, failed, failure_kind, "
            "started_at, ended_at) VALUES (:id, :bid, 'succeeded', 5, 4, 1, NULL, "
            "'2026-12-23 02:01:00', '2026-12-23 02:05:00')"
        ),
        {"id": f"r-{uid}", "bid": f"b-{uid}"},
    )
    await db.commit()

    row = next(
        r
        for r in (await client.get("/api/workbench", params={"system_id": proj.id})).json()["requirements"]
        if r["id"] == req.id
    )
    assert row["plan"]["chars"] == 5
    assert row["notify"] == {
        "at": row["notify"]["at"],
        "ok": True,
        "reason": "mr_merged",
        "channel": "octo",
    }
    assert row["notify"]["at"]
    assert row["created_at"]

    # QA 汇总
    assert row["test"]["task_id"] == f"tt-{uid}"
    assert row["test"]["batch_id"] == f"b-{uid}"
    assert row["test"]["status"] == "completed_with_failures"
    assert row["test"]["total"] == 5 and row["test"]["passed"] == 4 and row["test"]["failed"] == 1
    assert row["test"]["not_run"] == 0 and row["test"]["environment"] == "测试环境"
    assert row["test"]["started_at"] and row["test"]["ended_at"]

    tasks_by_code = {t["code"]: t for t in row["tasks"]}
    merged = tasks_by_code[task_merged_code]
    assert merged["outcome"] == "merged"
    assert merged["expert_name"] == "张三"
    assert merged["started_at"] and merged["finished_at"] and merged["merged_at"]
    assert merged["notify"]["ok"] is True and merged["notify"]["channel"] == "octo"
    assert merged["mr"]["title"] == "已合并 MR"
    assert merged["mr"]["issues"] == 3 and merged["mr"]["blockers"] == 2 and merged["mr"]["suggestions"] == 1
    assert merged["mr"]["merge_commit_sha"] == "c" * 40
    assert merged["merge_blocker"] is None
    assert merged["ci"]["status"] == "success" and merged["ci"]["duration"] == 12.5
    assert merged["ci"]["updated_at"] == "2026-12-23T01:02:03+00:00"

    failed = tasks_by_code[task_failed_code]
    assert failed["merge_blocker"] == "ci:failed"
    assert failed["ci"]["status"] == "failed" and failed["ci"]["pipeline_id"] == 78
    assert failed["ci"]["failed_jobs"] == [{"name": "unit-test", "stage": "test"}]
    assert failed["ci"]["duration"] == 300.0
    assert failed["started_at"] and failed["finished_at"] is None

    # Bug 反馈卡：父需求链接 + 来源部署环境/sha
    bug_row = next(
        r
        for r in (await client.get("/api/workbench", params={"system_id": proj.id})).json()["requirements"]
        if r["id"] == bug.id
    )
    assert bug_row["bug_summary"] == "线上登录失败，点击无响应"
    assert bug_row["parent_code"] == parent.code and bug_row["parent_title"] == "父需求"
    assert bug_row["source_deploy"]["environment"] == "test"
    assert bug_row["source_deploy"]["sha"] == "e" * 40


def _reset_workbench_caches():
    from vega.routers import workbench as wb

    wb._gl_group_rows.clear()
    wb._nl_group_rows.clear()
    wb._gl_cache_max_id = None
    wb._nl_cache_max_id = None


def _legacy_parse_event(event_type: str, payload):
    """旧实现（workbench 每次拉 2000 条 payload 后循环体）的逐事件解析口径。"""
    from vega.routers.workbench import _event_project_id, _webhook_iso

    if not isinstance(payload, dict):
        return None
    gl_pid = _event_project_id(payload)
    attrs = payload.get("object_attributes") or {}
    if gl_pid is None or not isinstance(attrs, dict):
        return None
    if event_type == "Pipeline Hook":
        failed_jobs = []
        for job in payload.get("builds") or []:
            if (
                isinstance(job, dict)
                and job.get("status") == "failed"
                and not job.get("allow_failure")
            ):
                failed_jobs.append({"name": job.get("name"), "stage": job.get("stage")})
        duration = attrs.get("duration")
        try:
            duration = float(duration) if duration is not None else None
        except (TypeError, ValueError):
            duration = None
        return {
            "kind": "pipeline",
            "project_id": gl_pid,
            "pipeline": {
                "id": attrs.get("id"),
                "sha": str(attrs.get("sha") or ""),
                "status": attrs.get("status"),
                "name": attrs.get("name"),
                "url": attrs.get("url") or attrs.get("web_url"),
                "duration": duration,
                "updated_at": _webhook_iso(attrs.get("updated_at") or attrs.get("finished_at")),
                "failed_jobs": failed_jobs,
            },
        }
    iid = attrs.get("iid")
    sha = attrs.get("merge_commit_sha") or attrs.get("squash_commit_sha")
    if iid is not None and sha:
        try:
            return {"kind": "merge", "project_id": gl_pid, "iid": int(iid), "sha": str(sha)}
        except (TypeError, ValueError):
            return None
    return None


def test_compact_gitlab_event_matches_legacy_parsing():
    """同输入下精简事件缓存与旧循环体解析结果逐字段一致（含畸形/边界 payload）。"""
    from vega.routers import workbench as wb

    now_ts = 1797990000
    cases = [
        (
            "Pipeline Hook",
            {
                "project": {"id": 7},
                "object_attributes": {
                    "id": 1,
                    "sha": "a" * 40,
                    "status": "failed",
                    "name": "verify",
                    "web_url": "http://gl/p/1",
                    "duration": "12.5",
                    "finished_at": now_ts,
                },
                "builds": [
                    {"name": "unit", "stage": "test", "status": "failed", "allow_failure": False},
                    {"name": "lint", "stage": "lint", "status": "failed", "allow_failure": True},
                    {"name": "opt", "stage": "opt", "status": "success"},
                    "not-a-dict",
                ],
            },
        ),
        (
            "Pipeline Hook",
            {
                "project_id": "9",
                "object_attributes": {
                    "id": 2,
                    "sha": None,
                    "status": "success",
                    "url": "http://gl/p/2",
                    "duration": "not-a-number",
                    "updated_at": "2026-12-23T01:02:03Z",
                    "finished_at": "should-be-ignored",
                },
                "builds": None,
            },
        ),
        (
            "Pipeline Hook",
            {"project": {"id": 7}, "object_attributes": []},
        ),
        (
            "Pipeline Hook",
            {"project": {"id": None}, "object_attributes": {"id": 3, "sha": "x"}},
        ),
        ("Pipeline Hook", "not-a-dict"),
        (
            "Merge Request Hook",
            {
                "project_id": 7,
                "object_attributes": {"iid": 41, "merge_commit_sha": "c" * 40},
            },
        ),
        (
            "Merge Request Hook",
            {
                "project": {"id": 9},
                "object_attributes": {
                    "iid": "42",
                    "merge_commit_sha": "",
                    "squash_commit_sha": "d" * 40,
                },
            },
        ),
        ("Merge Request Hook", {"project": {"id": 9}, "object_attributes": {"iid": 43}}),
        ("Merge Request Hook", {"project": {"id": 9}, "object_attributes": {"iid": "bad", "merge_commit_sha": "x"}}),
    ]
    for etype, payload in cases:
        assert wb._compact_gitlab_event(etype, payload) == _legacy_parse_event(etype, payload)


async def test_workbench_event_and_notify_cache_refresh_incrementally(client, db, seeded):
    """缓存按 MAX(id) 增量刷新：新增事件/通知立即生效；窗口内最新事件优先，非法边界不算通知。"""
    from vega.routers import workbench as wb

    _reset_workbench_caches()
    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    proj, group, person = seeded["project"], seeded["group"], seeded["person"]
    uid = uuid.uuid4().hex[:8]
    req_code, task_code = f"REQ-WBC-{uid}", f"TASK-WBC-{uid}"
    req = Requirement(
        system_id=proj.id,
        code=req_code,
        title="缓存增量刷新",
        status="claimed",
        req_type="requirement",
        claimant_id=person.id,
    )
    db.add(req)
    await db.flush()
    db.add(RequirementDoc(requirement_id=req.id, filename="需求.md", version=1, is_final=True, content=b"x"))
    task = DevTask(
        requirement_id=req.id,
        system_id=proj.id,
        code=task_code,
        status="mr_created",
        creator_id=person.id,
        mr_iid=77,
    )
    db.add(task)
    db.add(
        MrReview(
            system_id=proj.id,
            group_id=group.id,
            mr_iid=77,
            head_sha="a" * 40,
            title="缓存 MR",
            verdict="approve",
            gate="",
            pipeline_url="http://gl/p/old",
        )
    )
    db.add(
        GitlabEvent(
            group_id=group.id,
            event_type="Pipeline Hook",
            payload={
                "project": {"id": proj.gitlab_project_id},
                "object_attributes": {
                    "id": 701,
                    "sha": "a" * 40,
                    "status": "failed",
                    "url": "http://gl/p/701",
                    "duration": "8.5",
                    "updated_at": "2026-12-23T01:00:00Z",
                },
                "builds": [
                    {"name": "unit", "stage": "test", "status": "failed", "allow_failure": False},
                    {"name": "lint", "stage": "lint", "status": "failed", "allow_failure": True},
                ],
            },
        )
    )
    db.add(
        GitlabEvent(
            group_id=group.id,
            event_type="Merge Request Hook",
            payload={
                "project_id": proj.gitlab_project_id,
                "object_attributes": {"iid": 77, "merge_commit_sha": "b" * 40},
            },
        )
    )
    db.add(
        NotifyLog(
            group_id=group.id,
            content=f"需求 {req_code} 通知已发送",
            reason="old_notify",
            ok=True,
        )
    )
    await db.commit()

    async def fetch_row():
        data = (await client.get("/api/workbench", params={"system_id": proj.id})).json()
        return next(r for r in data["requirements"] if r["id"] == req.id), next(
            t for t in next(r for r in data["requirements"] if r["id"] == req.id)["tasks"]
            if t["id"] == task.id
        )

    row, item = await fetch_row()
    assert item["ci"]["pipeline_id"] == 701 and item["ci"]["status"] == "failed"
    assert item["ci"]["duration"] == 8.5
    assert item["ci"]["failed_jobs"] == [{"name": "unit", "stage": "test"}]
    assert item["mr"]["merge_commit_sha"] == "b" * 40
    assert row["notify"]["reason"] == "old_notify"

    # 新增事件后二次请求：缓存增量补拉，最新流水线/合并 commit 生效
    db.add(
        GitlabEvent(
            group_id=group.id,
            event_type="Pipeline Hook",
            payload={
                "project": {"id": proj.gitlab_project_id},
                "object_attributes": {
                    "id": 702,
                    "sha": "a" * 40,
                    "status": "success",
                    "url": "http://gl/p/702",
                    "duration": 3,
                    "updated_at": "2026-12-23T02:00:00Z",
                },
                "builds": [],
            },
        )
    )
    db.add(
        GitlabEvent(
            group_id=group.id,
            event_type="Merge Request Hook",
            payload={
                "project": {"id": proj.gitlab_project_id},
                "object_attributes": {"iid": 77, "squash_commit_sha": "c" * 40},
            },
        )
    )
    # code 嵌在字母数字中间，边界正则不应命中
    db.add(
        NotifyLog(
            group_id=group.id,
            content=f"X{task_code}Y",
            reason="bad_boundary_notify",
            ok=False,
        )
    )
    await db.commit()
    row, item = await fetch_row()
    assert item["ci"]["pipeline_id"] == 702 and item["ci"]["status"] == "success"
    assert item["ci"]["duration"] == 3.0 and item["ci"]["failed_jobs"] == []
    assert item["mr"]["merge_commit_sha"] == "c" * 40
    assert item["notify"] is None  # 旧通知只提需求 code，任务 code 的边界不匹配日志不算
    assert row["notify"]["reason"] == "old_notify"  # 非法边界日志未覆盖合法通知

    db.add(
        NotifyLog(
            group_id=group.id,
            content=f"任务 {task_code} 状态更新",
            reason="new_notify",
            ok=False,
        )
    )
    await db.commit()
    row, item = await fetch_row()
    assert item["notify"]["reason"] == "new_notify" and item["notify"]["ok"] is False


async def test_gitlab_event_cache_window_and_multi_group_merge(db, monkeypatch):
    """缓存精确复刻旧 LIMIT 语义：单组最近 N 行（畸形行也占位）、多组合并再取最新 N 行。"""
    from vega.routers import workbench as wb

    _reset_workbench_caches()
    monkeypatch.setattr(wb, "_WORKBENCH_EVENT_WINDOW", 3)
    g1 = DevGroup(name=f"wb-win1-{uuid.uuid4().hex[:8]}")
    g2 = DevGroup(name=f"wb-win2-{uuid.uuid4().hex[:8]}")
    db.add_all([g1, g2])
    await db.flush()

    def pipe(pid: int, sha: str):
        return GitlabEvent(
            group_id=pid,
            event_type="Pipeline Hook",
            payload={
                "project": {"id": 100},
                "object_attributes": {"id": int(sha[:2]), "sha": sha, "status": "failed"},
                "builds": [],
            },
        )

    def merge(pid: int, iid: int, sha: str):
        return GitlabEvent(
            group_id=pid,
            event_type="Merge Request Hook",
            payload={
                "project": {"id": 100},
                "object_attributes": {"iid": iid, "merge_commit_sha": sha},
            },
        )

    e1 = pipe(g1.id, "11" + "a" * 38)
    e2 = GitlabEvent(group_id=g1.id, event_type="Pipeline Hook", payload={})  # 畸形占位行
    e3 = merge(g1.id, 1, "aa" * 20)
    e4 = merge(g2.id, 2, "bb" * 20)
    e5 = pipe(g1.id, "55" + "a" * 38)
    db.add_all([e1, e2, e3, e4, e5])
    await db.commit()
    assert e1.id < e2.id < e3.id < e4.id < e5.id

    # 单组：g1 窗口是 e5、e3、e2（畸形行占掉一个名额，e1 被挤出）
    g1_records = await wb._gitlab_event_records(db, {g1.id})
    assert [r["kind"] for r in g1_records] == ["pipeline", "merge"]
    assert g1_records[0]["pipeline"]["sha"].startswith("55")
    assert all(not r["pipeline"]["sha"].startswith("11") for r in g1_records if r["kind"] == "pipeline")

    # 多组：每组各保留最近 3 行，合并后按事件 id 取最新 3 行 = e5、e4、e3
    both = await wb._gitlab_event_records(db, {g1.id, g2.id})
    assert [(r["kind"], r.get("iid")) for r in both] == [
        ("pipeline", None),
        ("merge", 2),
        ("merge", 1),
    ]

    # 增量新增 e6：g1 窗口滚动为 e6、e5、e3
    e6 = pipe(g1.id, "66" + "a" * 38)
    db.add(e6)
    await db.commit()
    both = await wb._gitlab_event_records(db, {g1.id, g2.id})
    assert [r["kind"] for r in both] == ["pipeline", "pipeline", "merge"]
    shas = [r["pipeline"]["sha"][:2] for r in both if r["kind"] == "pipeline"]
    assert shas == ["66", "55"] and both[2]["iid"] == 2

    _reset_workbench_caches()


async def test_notify_log_cache_window_semantics(db, monkeypatch):
    """通知缓存同样按组保留最新 N 行并增量刷新（旧 ORDER BY id DESC LIMIT 4000）。"""
    from vega.routers import workbench as wb

    _reset_workbench_caches()
    monkeypatch.setattr(wb, "_NOTIFY_LOG_WINDOW", 2)
    g = DevGroup(name=f"wb-nl-{uuid.uuid4().hex[:8]}")
    db.add(g)
    await db.flush()
    db.add_all(
        [
            NotifyLog(group_id=g.id, content="c1", reason="r1", ok=True),
            NotifyLog(group_id=g.id, content="c2", reason="r2", ok=True),
            NotifyLog(group_id=g.id, content="c3", reason="r3", ok=False),
        ]
    )
    await db.commit()
    rows = await wb._notify_log_rows(db, {g.id})
    assert [r[0] for r in rows] == ["c3", "c2"]

    db.add(NotifyLog(group_id=g.id, content="c4", reason="r4", ok=True))
    await db.commit()
    rows = await wb._notify_log_rows(db, {g.id})
    assert [r[0] for r in rows] == ["c4", "c3"]

    _reset_workbench_caches()
