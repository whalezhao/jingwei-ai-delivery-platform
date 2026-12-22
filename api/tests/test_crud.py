"""CRUD API 流：登录 → 人员 → 研发组 → 项目 → 需求 → 认领 → 上传文档。"""

from __future__ import annotations

import io

from conftest import login_as
from vega.config import get_settings


async def test_full_crud_flow(admin_client, client, db, seeded):
    c = admin_client
    # 人员
    r = await c.post(
        "/api/people",
        json={"name": "李四", "gitlab_username": "lisi", "gitlab_email": "lisi@test.cn", "password": "pw2"},
    )
    assert r.status_code == 200, r.text
    lisi = r.json()
    assert lisi["has_llm_key"] is False

    # 平台内建端点（无 base_url）：未登记的模型名保存即报错，错误里点名模型
    r = await c.put(f"/api/people/{lisi['id']}", json={"llm_model": "workbuddy/deepseek-v4.1-flash"})
    assert r.status_code == 400
    assert "workbuddy/deepseek-v4.1-flash" in r.text

    # 人员 LLM 配置：写不读（key 不回显）；自定义上游不校验模型名
    r = await c.put(f"/api/people/{lisi['id']}", json={"llm_base_url": "http://x/v1", "llm_api_key": "sk-x", "llm_model": "deepseek-v4.1-flash"})
    assert r.status_code == 200
    assert "llm_api_key" not in r.json()
    assert r.json()["has_llm_key"] is True

    # 已配置自定义 base_url 后，PUT 只带未登记的 llm_model 也放行（按记录现值判断）
    r = await c.put(f"/api/people/{lisi['id']}", json={"llm_model": "workbuddy/deepseek-v4.1-flash"})
    assert r.status_code == 200
    assert r.json()["llm_model"] == "workbuddy/deepseek-v4.1-flash"

    # 研发组
    r = await c.post(
        "/api/groups",
        json={"name": "平台组", "gitlab_base_url": "http://gitlab.test", "gitlab_token": "tok", "octo_group_no": "G1", "am_team_id": "T1"},
    )
    assert r.status_code == 200, r.text
    group = r.json()
    assert group["has_gitlab_token"] is True

    # webhook 信息已收敛到集成中心（单址 + secret 识别组）
    r = await c.get(f"/api/groups/{group['id']}/webhook-info")
    assert r.status_code == 404
    r = await c.get("/api/integrations/summary")
    assert r.status_code == 200
    assert r.json()["webhook_url"] == "http://api.test/webhooks/gitlab"

    # 项目（挂 PM）
    r = await c.post(
        "/api/systems",
        json={
            "group_id": group["id"],
            "gitlab_project_id": 42,
            "path": "team/new-repo",
            "name": "new-repo",
            "code_prefix": "nr",
            "tech_lead_person_ids": [lisi["id"]],
            # 前缀在新建时就要落库：只放在 PUT 会导致新建表单里填的规则被静默丢弃
            "audit_prefixes": ["api/", "src/"],
            "auto_approve_prefixes": [""],
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["code_prefix"] == "NR"
    assert r.json()["tech_lead_person_ids"] == [lisi["id"]]
    assert r.json()["mr_target_branch"] == "nightly"
    assert r.json()["audit_prefixes"] == ["api/", "src/"]
    assert r.json()["auto_approve_prefixes"] == [""]

    # 需求（seeded 项目的成员才可认领）
    _, zhangsan = await login_as(client, db, seeded["person"].gitlab_username)
    r = await c.post("/api/requirements", json={"system_id": seeded["project"].id, "title": "登录功能", "description": "支持 SSO"})
    assert r.status_code == 200, r.text
    req = r.json()
    assert req["code"].startswith("REQ-TEST-")

    # 张三登录并认领
    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    r = await client.post(f"/api/requirements/{req['id']}/claim")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "claimed"
    assert r.json()["claimant_name"] == "张三"

    # 重复认领被拒
    r = await client.post(f"/api/requirements/{req['id']}/claim")
    assert r.status_code == 400

    # 上传 md 文档
    files = {"file": ("需求说明.md", io.BytesIO("# 需求\n支持手机号登录".encode()), "text/markdown")}
    r = await client.post(f"/api/requirements/{req['id']}/docs", files=files)
    assert r.status_code == 200, r.text
    # 共享测试库：doc id 不从 1 开始，从列表取本需求刚传的 md
    doc_id = next(d["id"] for d in (await client.get(f"/api/requirements/{req['id']}/docs")).json() if d["filename"] == "需求说明.md")
    r = await client.get(f"/api/requirements/{req['id']}/docs/{doc_id}")
    assert "手机号登录" in r.json()["content"]

    # docx 走 mammoth
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:  # 极简 docx（mammoth 容忍缺样式）
        z.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>docx内容ABC</w:t></w:r></w:p></w:body></w:document>')
    files = {"file": ("a.docx", io.BytesIO(buf.getvalue()), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")}
    r = await client.post(f"/api/requirements/{req['id']}/docs", files=files)
    assert r.status_code == 200, r.text

    # 未登录访问被拒
    import httpx as _h

    anon = _h.AsyncClient(transport=client._transport, base_url="http://api.test")
    r = await anon.get("/api/people")
    assert r.status_code == 401
    await anon.aclose()


async def test_system_dev_base_branch_create_update_clear(admin_client, seeded):
    """系统 AI 开发基准分支：创建、更新、省略不动、空串/null/空白清空回退默认。"""
    import uuid

    c = admin_client
    base = {
        "group_id": seeded["group"].id,
        "gitlab_project_id": uuid.uuid4().int % 1_000_000 + 700_000,
        "path": "team/dev-base",
        "name": f"dev-base-{uuid.uuid4().hex[:6]}",
        "code_prefix": "dbb",
    }
    r = await c.post("/api/systems", json={**base, "dev_base_branch": "  develop  "})
    assert r.status_code == 200, r.text
    system = r.json()
    assert system["dev_base_branch"] == "develop"
    assert system["default_branch"] == "master"

    # 省略该字段：保持现值
    r = await c.put(f"/api/systems/{system['id']}", json={"name": "dev-base-renamed"})
    assert r.status_code == 200, r.text
    assert r.json()["dev_base_branch"] == "develop"

    # 改值
    r = await c.put(f"/api/systems/{system['id']}", json={"dev_base_branch": "release/2026"})
    assert r.status_code == 200, r.text
    assert r.json()["dev_base_branch"] == "release/2026"

    # 空串清空
    r = await c.put(f"/api/systems/{system['id']}", json={"dev_base_branch": ""})
    assert r.status_code == 200, r.text
    assert r.json()["dev_base_branch"] is None

    # 纯空白同样清空；null 同样清空
    r = await c.put(f"/api/systems/{system['id']}", json={"dev_base_branch": "hotfix"})
    assert r.json()["dev_base_branch"] == "hotfix"
    r = await c.put(f"/api/systems/{system['id']}", json={"dev_base_branch": "   "})
    assert r.json()["dev_base_branch"] is None
    r = await c.put(f"/api/systems/{system['id']}", json={"dev_base_branch": "hotfix"})
    r = await c.put(f"/api/systems/{system['id']}", json={"dev_base_branch": None})
    assert r.status_code == 200, r.text
    assert r.json()["dev_base_branch"] is None

    # 创建时空值落库为 null
    r = await c.post(
        "/api/systems",
        json={
            **base,
            "gitlab_project_id": base["gitlab_project_id"] + 1,
            "dev_base_branch": "   ",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["dev_base_branch"] is None


async def test_system_gitlab_refs_endpoint(admin_client, db, seeded, monkeypatch):
    """分支下拉接口：返回分支+tag（同名 tag 去重），各种不可用场景返回可读 error 不抛错。"""
    import uuid

    import httpx

    from vega.gitlab import GitlabClient
    from vega.models import DevGroup

    async def fake_branches(self, client, project_id):
        assert project_id == 1001
        assert self.token == "gl-token"
        return [{"name": "master"}, {"name": "develop"}, {"name": "v1.0"}]

    async def fake_tags(self, client, project_id):
        assert project_id == 1001
        return [{"name": "v1.0"}, {"name": "v2.0"}]

    monkeypatch.setattr(GitlabClient, "list_branches", fake_branches)
    monkeypatch.setattr(GitlabClient, "list_tags", fake_tags)

    r = await admin_client.get(
        "/api/systems/gitlab-refs",
        params={"group_id": seeded["group"].id, "gitlab_project_id": 1001},
    )
    assert r.status_code == 200, r.text
    assert r.json() == {
        "branches": ["master", "develop", "v1.0"],
        "tags": ["v2.0"],
        "error": None,
    }

    # 缺参数：可读错误 + 空列表
    r = await admin_client.get("/api/systems/gitlab-refs", params={"group_id": seeded["group"].id})
    assert r.status_code == 200
    body = r.json()
    assert body["branches"] == [] and body["tags"] == [] and "GitLab 项目 ID" in body["error"]

    # 组不存在 / 未配置 GitLab
    r = await admin_client.get(
        "/api/systems/gitlab-refs", params={"group_id": 999_999, "gitlab_project_id": 1}
    )
    assert r.json()["error"] == "研发组不存在"
    group = DevGroup(name=f"nogl-{uuid.uuid4().hex[:6]}", webhook_secret=uuid.uuid4().hex)
    db.add(group)
    await db.commit()
    r = await admin_client.get(
        "/api/systems/gitlab-refs", params={"group_id": group.id, "gitlab_project_id": 1}
    )
    assert r.status_code == 200
    assert r.json()["branches"] == [] and "未配置 GitLab" in r.json()["error"]

    # GitLab 不可达：错误文案进 error，不阻塞弹窗
    async def boom(self, client, project_id):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(GitlabClient, "list_branches", boom)
    r = await admin_client.get(
        "/api/systems/gitlab-refs",
        params={"group_id": seeded["group"].id, "gitlab_project_id": 1001},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["branches"] == [] and body["tags"] == []
    assert "读取 GitLab 分支失败" in body["error"]


async def test_requirement_tags_and_iteration_status(client, db, seeded):
    """迭代版本标签去重归一；已上线的需求迭代状态自动是「正式」，标签仍可改。"""
    from vega.models import Requirement

    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    req = (
        await client.post("/api/requirements", json={"system_id": seeded["project"].id, "title": "迭代标签"})
    ).json()
    assert req["iteration_status"] == "iterating" and req["tags"] == []

    r = await client.put(f"/api/requirements/{req['id']}/tags", json={"tags": [" V2.3 ", "V2.3", "V2.4", "  "]})
    assert r.status_code == 200, r.text
    assert r.json()["tags"] == ["V2.3", "V2.4"]  # 去空白、去重、丢空值

    row = await db.get(Requirement, req["id"])
    row.status = "online"  # 等价于任务全部合入后的状态
    await db.commit()
    r = await client.get(f"/api/requirements/{req['id']}")
    assert r.json()["iteration_status"] == "formal"
    r = await client.put(f"/api/requirements/{req['id']}/tags", json={"tags": ["V3.0"]})
    assert r.status_code == 200 and r.json()["tags"] == ["V3.0"]  # 已上线后仍可打版本标签


async def test_avatar_preset_roundtrip(admin_client):
    """头像只收内置预设 key：写入、清空、非法值拒绝（含路径穿越）。"""
    r = await admin_client.post("/api/people", json={"name": "头像测试", "avatar": "a3"})
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    assert r.json()["avatar"] == "a3"

    r = await admin_client.put(f"/api/people/{pid}", json={"avatar": ""})
    assert r.status_code == 200 and r.json()["avatar"] is None

    r = await admin_client.put(f"/api/people/{pid}", json={"avatar": "nope"})
    assert r.status_code == 400
    r = await admin_client.put(f"/api/people/{pid}", json={"avatar": "../a1"})
    assert r.status_code == 422


async def test_list_filters_group_project_status_keyword(admin_client, db, seeded):
    """列表组过滤 + 任务项目/状态/关键字过滤；关键字大小写不敏感且 % 按字面匹配。"""
    from vega.models import DevTask

    c = admin_client

    g1, p1 = seeded["group"].id, seeded["project"].id
    r = await c.post("/api/groups", json={"name": "筛选组", "gitlab_base_url": "http://gitlab.test"})
    assert r.status_code == 200, r.text
    g2 = r.json()["id"]
    r = await c.post(
        "/api/systems",
        json={"group_id": g2, "gitlab_project_id": 9001, "path": "team/other", "name": "other", "code_prefix": "OTH"},
    )
    assert r.status_code == 200, r.text
    p2 = r.json()["id"]

    req1 = (await c.post("/api/requirements", json={"system_id": p1, "title": "本组需求"})).json()["id"]
    req2 = (await c.post("/api/requirements", json={"system_id": p2, "title": "外组需求"})).json()["id"]

    # 需求：按组过滤
    ids = {r["id"] for r in (await c.get("/api/requirements", params={"group_id": g1})).json()}
    assert req1 in ids and req2 not in ids

    # 任务：组 / 项目 / 状态 / 关键字
    db.add(DevTask(requirement_id=req1, code="ALPHA-1", title="登录功能", status="done", creator_id=seeded["person"].id))
    db.add(DevTask(requirement_id=req2, code="BETA-2", title="支付功能", status="running", creator_id=seeded["person"].id))
    await db.commit()

    def codes(rows):
        return {t["code"] for t in rows}

    assert codes((await c.get("/api/dev-tasks", params={"group_id": g1})).json()) >= {"ALPHA-1"}
    assert "BETA-2" not in codes((await c.get("/api/dev-tasks", params={"group_id": g1})).json())
    assert codes((await c.get("/api/dev-tasks", params={"system_id": p2})).json()) == {"BETA-2"}
    assert codes((await c.get("/api/dev-tasks", params={"system_id": p1, "status": "done"})).json()) >= {"ALPHA-1"}
    assert codes((await c.get("/api/dev-tasks", params={"q": "alpha"})).json()) == {"ALPHA-1"}
    assert (await c.get("/api/dev-tasks", params={"q": "%"})).json() == []

    # 人员：按组成员过滤（刚建的人不在任何组）
    r = await c.post("/api/people", json={"name": "组外人员"})
    outsider = r.json()["id"]
    pids = {p["id"] for p in (await c.get("/api/people", params={"group_id": g1})).json()}
    assert seeded["person"].id in pids and outsider not in pids


async def test_llm_effort_rejects_unknown_level(admin_client):
    """思考等级只收 claude --effort 全量档位，乱值 422 挡在写库前。"""
    r = await admin_client.post(
        "/api/people",
        json={"name": "档位测试", "llm_effort": "ultra"},
    )
    assert r.status_code == 422
    # 全量档位都要能过（high/max 是补全的档）
    for lv in ("low", "medium", "high", "xhigh", "max"):
        r = await admin_client.post(
            "/api/people", json={"name": f"档位-{lv}", "llm_effort": lv}
        )
        assert r.status_code == 200, (lv, r.text)
    # 前端「未设置」传空串：等价 null，不能 422
    r = await admin_client.post("/api/people", json={"name": "档位-空", "llm_effort": ""})
    assert r.status_code == 200, r.text
    assert r.json()["llm_effort"] is None
    r = await admin_client.post("/api/groups", json={"name": "档位组-空", "llm_effort": ""})
    assert r.status_code == 200, r.text
    assert r.json()["llm_effort"] is None


async def test_llm_auto_compact_validation(admin_client):
    """自动压缩阈值：空=继承，auto 或 >=100000 整数；非法值返回可读 400。"""
    r = await admin_client.post(
        "/api/people", json={"name": "压缩-400k", "llm_auto_compact": "400000"}
    )
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    assert r.json()["llm_auto_compact"] == "400000"

    # API 直接传数字也接受，规范成字符串
    r = await admin_client.put(f"/api/people/{pid}", json={"llm_auto_compact": 200000})
    assert r.status_code == 200 and r.json()["llm_auto_compact"] == "200000"
    r = await admin_client.put(f"/api/people/{pid}", json={"llm_auto_compact": "auto"})
    assert r.status_code == 200 and r.json()["llm_auto_compact"] == "auto"
    # 空串 = 清除，继承下一级
    r = await admin_client.put(f"/api/people/{pid}", json={"llm_auto_compact": ""})
    assert r.status_code == 200 and r.json()["llm_auto_compact"] is None

    # 非法值：可读 400，不写库
    for bad in ("99999", "abc", "-1", "100.5", "100k"):
        r = await admin_client.put(f"/api/people/{pid}", json={"llm_auto_compact": bad})
        assert r.status_code == 400, (bad, r.text)
        assert "自动压缩阈值" in r.json()["detail"]
    r = await admin_client.post(
        "/api/people", json={"name": "压缩-坏", "llm_auto_compact": "99999"}
    )
    assert r.status_code == 400

    # 研发组同样规则
    r = await admin_client.post("/api/groups", json={"name": "压缩组", "llm_auto_compact": "400000"})
    assert r.status_code == 200, r.text
    gid = r.json()["id"]
    assert r.json()["llm_auto_compact"] == "400000"
    r = await admin_client.put(f"/api/groups/{gid}", json={"llm_auto_compact": "auto"})
    assert r.status_code == 200 and r.json()["llm_auto_compact"] == "auto"
    r = await admin_client.put(f"/api/groups/{gid}", json={"llm_auto_compact": ""})
    assert r.status_code == 200 and r.json()["llm_auto_compact"] is None
    for bad in ("99999", "abc"):
        r = await admin_client.put(f"/api/groups/{gid}", json={"llm_auto_compact": bad})
        assert r.status_code == 400 and "自动压缩阈值" in r.json()["detail"]

    # 前端提示用的模型窗口选项
    r = await admin_client.get("/api/llm/options")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["default_model"] == get_settings().am_default_model
    assert body["context_windows"] == get_settings().claude_model_context_windows
    assert body["default_context_window"] == get_settings().claude_max_context_tokens


async def test_gitlab_member_snapshot(admin_client, db):
    """成员抽屉读快照：GET 直接返回库里的名单（不再实时拉项目）；成功拉取整组覆盖。"""
    from vega.jobs import _store_gitlab_members
    from vega.models import DevGroup, GitlabMember

    g = (await admin_client.post("/api/groups", json={"name": "快照组"})).json()
    db.add_all(
        [
            GitlabMember(group_id=g["id"], username="snap_a", name="甲", email="a@test.cn"),
            GitlabMember(group_id=g["id"], username="snap_b", name="乙", email=""),
        ]
    )
    await db.commit()

    r = await admin_client.get(f"/api/groups/{g['id']}/gitlab-users")
    assert r.status_code == 200, r.text
    assert [i["username"] for i in r.json()["items"]] == ["snap_a", "snap_b"]
    assert r.json()["error"] is None

    # 每次成功拉取整组覆盖：没出现在新名单里的人要被删掉
    grp = await db.get(DevGroup, g["id"])
    await _store_gitlab_members(db, grp, {"snap_b": {"name": "乙改", "email": "b@test.cn"}})
    await db.commit()
    r = await admin_client.get(f"/api/groups/{g['id']}/gitlab-users")
    assert r.json()["items"] == [{"username": "snap_b", "name": "乙改", "email": "b@test.cn"}]


async def test_octo_global_bot_token_roundtrip(admin_client):
    """集成中心只收一个全局 bot token：写入来源 db、留空保存即清除、没 token 时群列表给原因。"""
    r = await admin_client.get("/api/integrations/octo")
    assert r.status_code == 200, r.text
    assert r.json()["has_token"] is False

    r = await admin_client.put("/api/integrations/octo", json={"bot_token": " bot-abc "})
    assert r.status_code == 200, r.text
    assert r.json() == {"has_token": True, "source": "db"}
    assert (await admin_client.get("/api/integrations/octo")).json()["source"] == "db"

    r = await admin_client.put("/api/integrations/octo", json={"bot_token": ""})
    assert r.status_code == 200
    assert r.json()["has_token"] is False
    assert (await admin_client.get("/api/integrations/octo")).json()["source"] is None

    # 群列表：没 token 时直接给原因，不发网络请求
    r = await admin_client.get("/api/integrations/octo-groups")
    assert r.status_code == 200, r.text
    assert r.json()["items"] == [] and "VEGA_OCTO_API_URL" in (r.json()["error"] or "")


async def test_octo_groups_with_temp_token(admin_client, client, db, seeded, monkeypatch):
    """POST /api/integrations/octo-groups 用临时 token 拉群：不落库、空白回退全局、错误原样透出。"""
    from vega import octo
    from vega.models import AppSetting

    seen: dict = {}

    def fake_list_groups(token=None):
        seen["token"] = token
        if token == "bad-token":
            return [], "群列表拉取失败：HTTP Error 401: Unauthorized"
        return [{"group_no": "g1", "name": "一群"}], None

    monkeypatch.setattr(octo, "list_groups", fake_list_groups)

    r = await admin_client.post("/api/integrations/octo-groups", json={"token": " tmp-tok "})
    assert r.status_code == 200, r.text
    assert seen["token"] == "tmp-tok"
    assert r.json() == {"items": [{"group_no": "g1", "name": "一群"}], "error": None}

    # 临时 token 引发的错误照常透出，但响应里不回显 token 明文
    r = await admin_client.post("/api/integrations/octo-groups", json={"token": "bad-token"})
    assert r.status_code == 200
    assert r.json() == {"items": [], "error": "群列表拉取失败：HTTP Error 401: Unauthorized"}
    assert "bad-token" not in r.text

    # 不传 / null / 纯空白：走全局 token（传 None）
    for body in ({}, {"token": None}, {"token": "   "}):
        r = await admin_client.post("/api/integrations/octo-groups", json=body)
        assert r.status_code == 200, r.text
        assert seen["token"] is None, body

    # 临时 token 不落库
    assert await db.get(AppSetting, "octo_bot_token") is None

    # 权限：未登录 401；普通用户 403
    r = await client.post("/api/integrations/octo-groups", json={"token": "tmp-tok"})
    assert r.status_code == 401
    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    r = await client.post("/api/integrations/octo-groups", json={"token": "tmp-tok"})
    assert r.status_code == 403
    assert "tmp-tok" not in r.text


async def test_octo_groups_temp_token_global_fallback(admin_client, monkeypatch):
    """不传临时 token 时，真实 list_groups 用全局 token 作为 Bearer 发请求。"""
    from vega import octo

    auth_headers: list[str] = []

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return '[{"group_no": "g2", "name": "二群"}]'.encode()

    def fake_urlopen(req, timeout=None):
        auth_headers.append(req.get_header("Authorization"))
        return _Resp()

    monkeypatch.setattr(octo, "_api_url", lambda: "http://octo.test")
    monkeypatch.setattr(octo, "_global_token", "global-tok")
    monkeypatch.setattr(octo.urllib.request, "urlopen", fake_urlopen)

    r = await admin_client.post("/api/integrations/octo-groups", json={})
    assert r.status_code == 200, r.text
    assert r.json() == {"items": [{"group_no": "g2", "name": "二群"}], "error": None}
    assert auth_headers == ["Bearer global-tok"]


async def test_self_service_edit_scope(admin_client, client, db, seeded):
    """普通用户能改自己的资料/LLM/头像，但登录名、octo 绑定、管理员标记、直接改密码都要拒。"""
    r = await admin_client.post(
        "/api/people", json={"name": "自改", "gitlab_username": "selfedit", "password": "pw1"}
    )
    me = r.json()
    token, _ = await login_as(client, db, "selfedit", "pw1")
    client.headers["Authorization"] = f"Bearer {token}"

    ok = await client.put(
        f"/api/people/{me['id']}",
        json={"name": "自改2", "gitlab_email": "me@test.cn", "avatar": "a5", "llm_base_url": "http://x/v1"},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["name"] == "自改2" and ok.json()["avatar"] == "a5"

    # 前端回传整份表单：登录名/is_admin 是只读回显，值没变不能当成越权（否则改名都改不了）
    r = await client.put(
        f"/api/people/{me['id']}",
        json={"name": "自改3", "gitlab_username": "selfedit", "is_admin": False},
    )
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "自改3"

    for bad in ({"gitlab_username": "hijack"}, {"octo_uid": "uid-x"}, {"is_admin": True}, {"password": "pw2"}):
        r = await client.put(f"/api/people/{me['id']}", json=bad)
        assert r.status_code == 403, (bad, r.text)

    # 改别人一律 403
    other = await admin_client.post("/api/people", json={"name": "别人", "gitlab_username": "other1"})
    r = await client.put(f"/api/people/{other.json()['id']}", json={"name": "x"})
    assert r.status_code == 403

    # 密码走专用接口（校验旧密码）
    r = await client.post("/api/auth/password", json={"old": "pw1", "new": "pw2new"})
    assert r.status_code == 200, r.text


async def test_delete_requirement(client, db, seeded):
    """删除需求：连带清掉文档/方案/会话/事件/未开发任务；已进 MR 流程的拒绝删；删后取号不回退。"""
    from vega.models import DevTask, PlanEvent, PlanMessage, PlanVersion, Requirement, RequirementDoc
    from conftest import login_as

    token, person = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    pid = seeded["project"].id

    # 别人创建的需求，非认领人不能删
    r = await client.post("/api/requirements", json={"system_id": pid, "title": "待删"})
    req = r.json()
    other = await client.post("/api/requirements", json={"system_id": pid, "title": "别人的"})
    # 造全套子表数据
    db.add(RequirementDoc(requirement_id=req["id"], filename="需求.md", content=b"# x"))
    db.add(PlanVersion(requirement_id=req["id"], content="# 方案"))
    db.add(PlanMessage(requirement_id=req["id"], role="user", content="hi"))
    db.add(DevTask(requirement_id=req["id"], code=f"TASK-{req['code']}-1", creator_id=person.id))
    await db.commit()

    r = await client.delete(f"/api/requirements/{req['id']}")
    assert r.status_code == 200, r.text

    from sqlalchemy import func, select

    for model in (RequirementDoc, PlanVersion, PlanMessage, DevTask):
        left = await db.scalar(
            select(func.count()).select_from(model).where(model.requirement_id == req["id"])
        )
        assert left == 0, model.__name__
    assert await db.get(Requirement, req["id"]) is None

    # 取号不回退：删掉中间一个后新建，不能撞上仍在库里的旧号（code unique）。
    # 此刻库里只剩 other（后一号）；count+1 会算出与它相同的号直接冲突。
    fresh = await client.post("/api/requirements", json={"system_id": pid, "title": "删后新建"})
    assert fresh.status_code == 200, fresh.text
    assert int(fresh.json()["code"].rsplit("-", 1)[1]) > int(other.json()["code"].rsplit("-", 1)[1])

    # 任务已有 MR → 拒绝
    stuck = (await client.post("/api/requirements", json={"system_id": pid, "title": "开发中"})).json()
    db.add(
        DevTask(
            requirement_id=stuck["id"],
            code=f"TASK-{stuck['code']}-1",
            creator_id=person.id,
            status="reviewing",
            mr_iid=77,
        )
    )
    await db.commit()
    r = await client.delete(f"/api/requirements/{stuck['id']}")
    assert r.status_code == 400 and "不能删除" in r.json()["detail"]
    assert await db.get(Requirement, stuck["id"]) is not None


async def test_llm_model_only_validated_for_platform_endpoint(admin_client):
    """自定义上游（有 llm_base_url）可用任意模型名；平台端点仍只收登记过的名字。"""
    r = await admin_client.post("/api/groups", json={"name": "模型校验组"})
    assert r.status_code == 200, r.text
    gid = r.json()["id"]

    # 平台端点：未登记名 400
    r = await admin_client.put(f"/api/groups/{gid}", json={"llm_model": "workbuddy/deepseek-v4.1-flash"})
    assert r.status_code == 400

    # 带自定义 base_url：同一次保存里的任意模型名放行
    r = await admin_client.put(
        f"/api/groups/{gid}",
        json={"llm_base_url": "http://up.llm/v1", "llm_model": "workbuddy/deepseek-v4.1-flash"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["llm_model"] == "workbuddy/deepseek-v4.1-flash"

    # PUT 只带 llm_model：按记录现值 base_url 判断，仍然放行
    r = await admin_client.put(f"/api/groups/{gid}", json={"llm_model": "another/private-model"})
    assert r.status_code == 200, r.text
    assert r.json()["llm_model"] == "another/private-model"
