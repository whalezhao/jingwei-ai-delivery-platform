"""系统详情时间线：定稿需求/方案节点与只读文档读取。"""

from __future__ import annotations

from datetime import datetime, timezone

from conftest import login_as
from vega.models import PlanVersion, Requirement, RequirementDoc


async def test_system_timeline_lists_final_nodes_and_reads_docs(client, db, seeded):
    from sqlalchemy import delete

    pid = seeded["project"].id
    req = Requirement(
        system_id=pid,
        code=f"TEST-TL-{pid}",
        title="缓存中心监控优化",
        status="confirmed",
        claimant_id=seeded["person"].id,
        plan_md="# 旧方案",
    )
    db.add(req)
    await db.flush()
    final_doc = RequirementDoc(
        requirement_id=req.id,
        filename="需求说明书 V2.md",
        version=2,
        is_final=True,
        content="# 需求定稿正文".encode(),
        created_at=datetime(2026, 12, 17, 11, 53, tzinfo=timezone.utc),
    )
    draft_doc = RequirementDoc(
        requirement_id=req.id,
        filename="需求说明书 V1.md",
        version=1,
        is_final=False,
        content=b"# draft",
    )
    final_plan = PlanVersion(
        requirement_id=req.id,
        version=3,
        is_final=True,
        content="<!-- vega:plan:begin -->\n# REQ-《缓存中心监控优化》技术方案\n正文",
        created_at=datetime(2026, 12, 17, 15, 1, tzinfo=timezone.utc),
    )
    draft_plan = PlanVersion(requirement_id=req.id, version=2, is_final=False, content="# draft")
    db.add_all([final_doc, draft_doc, final_plan, draft_plan])
    await db.commit()

    try:
        # 非认领人的普通登录用户也能看系统时间线并打开定稿文档
        token, _ = await login_as(client, db, f"viewer-{pid}")
        client.headers["Authorization"] = f"Bearer {token}"

        r = await client.get(f"/api/systems/{pid}/timeline")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["system"]["id"] == pid
        events = body["events"]
        assert [e["kind"] for e in events] == ["plan", "requirement"]
        plan_ev, req_ev = events
        assert req_ev["name"] == "缓存中心监控优化"
        assert req_ev["version"] == 2
        assert req_ev["filename"] == "需求说明书 V2.md"
        assert req_ev["requirement_code"] == req.code
        assert req_ev["ref_id"] == final_doc.id
        assert req_ev["time"].startswith("2026-12-17T11:53")
        assert plan_ev["name"] == "REQ-《缓存中心监控优化》技术方案"
        assert plan_ev["version"] == 3
        assert plan_ev["ref_id"] == final_plan.id
        assert plan_ev["time"].startswith("2026-12-17T15:01")

        r = await client.get(f"/api/systems/{pid}/timeline/doc/{final_doc.id}")
        assert r.status_code == 200, r.text
        assert r.json()["content"] == "# 需求定稿正文"
        r = await client.get(f"/api/systems/{pid}/timeline/doc/{final_doc.id}/download")
        assert r.status_code == 200
        assert r.content == "# 需求定稿正文".encode()
        r = await client.get(f"/api/systems/{pid}/timeline/plan/{final_plan.id}")
        assert r.status_code == 200, r.text
        assert r.json()["content"].startswith("# REQ-《缓存中心监控优化》技术方案")
        assert "vega:plan:begin" not in r.json()["content"]

        # 草稿不能借系统时间线接口读出来
        assert (await client.get(f"/api/systems/{pid}/timeline/doc/{draft_doc.id}")).status_code == 404
        assert (await client.get(f"/api/systems/{pid}/timeline/plan/{draft_plan.id}")).status_code == 404
        assert (await client.get("/api/systems/999999/timeline")).status_code == 404
    finally:
        await db.execute(delete(PlanVersion).where(PlanVersion.requirement_id == req.id))
        await db.execute(delete(RequirementDoc).where(RequirementDoc.requirement_id == req.id))
        await db.execute(delete(Requirement).where(Requirement.id == req.id))
        await db.commit()
