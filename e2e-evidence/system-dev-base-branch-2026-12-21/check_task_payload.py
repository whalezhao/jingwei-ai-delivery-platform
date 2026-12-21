"""真实 HTTP 流程验证 AI 开发任务 payload 使用系统配置的 dev_base_branch。

前置：临时 API（127.0.0.1:8180）+ 种子库；系统已通过 UI 配成 develop/ai-base。
步骤：开发人员登录 → 建需求 → 认领 → 方案版本 → 定稿入队 dev_task → 读 runner_task.payload。
再调 PUT 清空系统基准分支重跑一遍，证明回退 default_branch；最后恢复配置。
"""

import json
import sqlite3
from pathlib import Path

import httpx

BASE = "http://127.0.0.1:8180"
DB = "/tmp/vega-e2e-devbase/e2e.db"
OUT = Path(__file__).resolve().parent
SYSTEM_ID = 1


def latest_dev_payload(req_id: int) -> dict:
    con = sqlite3.connect(DB)
    row = con.execute(
        "select payload from runner_task where requirement_id=? and type='dev_task' "
        "order by id desc limit 1",
        (req_id,),
    ).fetchone()
    con.close()
    assert row, f"no dev_task runner_task for requirement {req_id}"
    return json.loads(row[0])


def run_flow(c: httpx.Client, label: str) -> dict:
    r = c.post("/api/requirements", json={"system_id": SYSTEM_ID, "title": f"基准分支验证-{label}"})
    r.raise_for_status()
    req_id = r.json()["id"]
    c.post(f"/api/requirements/{req_id}/claim").raise_for_status()
    v = c.post(
        f"/api/requirements/{req_id}/plan-versions",
        json={"content": f"# 基准分支验证方案（{label}）\n按方案实现。"},
    )
    v.raise_for_status()
    f = c.post(f"/api/requirements/{req_id}/plan-versions/{v.json()['id']}/finalize")
    f.raise_for_status()
    task = c.get("/api/dev-tasks", params={"requirement_id": req_id})
    payload = latest_dev_payload(req_id)
    prompt_line = next(
        (ln for ln in payload["prompt"].splitlines() if ln.startswith("项目：")), None
    )
    return {
        "requirement_id": req_id,
        "requirement_code": f.json().get("code"),
        "task": task.json()[0] if task.status_code == 200 and task.json() else None,
        "payload_base_branch": payload["base_branch"],
        "payload_default_branch": payload["default_branch"],
        "payload_branch": payload["branch"],
        "prompt_base_line": prompt_line,
    }


def main() -> None:
    with httpx.Client(base_url=BASE, trust_env=False, timeout=30) as c:
        login = c.post("/api/auth/login", json={"username": "e2e_dev", "password": "pw"})
        login.raise_for_status()
        c.headers["Authorization"] = "Bearer " + login.json()["token"]
        admin = c.post("/api/auth/login", json={"username": "admin", "password": "vega"})
        admin.raise_for_status()
        admin_headers = {"Authorization": "Bearer " + admin.json()["token"]}

        systems = c.get("/api/systems").json()
        sys_cfg = next(s for s in systems if s["id"] == SYSTEM_ID)
        assert sys_cfg["dev_base_branch"] == "develop/ai-base", sys_cfg

        configured = run_flow(c, "configured")

        # 清空系统基准分支 → 回退 default_branch（PUT 系统需要管理员）
        r = c.put(f"/api/systems/{SYSTEM_ID}", json={"dev_base_branch": ""}, headers=admin_headers)
        r.raise_for_status()
        fallback = run_flow(c, "fallback")

        # 省略字段不动：恢复配置
        r = c.put(
            f"/api/systems/{SYSTEM_ID}",
            json={"dev_base_branch": "develop/ai-base"},
            headers=admin_headers,
        )
        r.raise_for_status()
        restored = r.json()["dev_base_branch"]

    out = {
        "system_config_before": {
            "dev_base_branch": sys_cfg["dev_base_branch"],
            "default_branch": sys_cfg["default_branch"],
            "mr_target_branch": sys_cfg["mr_target_branch"],
        },
        "configured_flow": configured,
        "fallback_flow": fallback,
        "restored_dev_base_branch": restored,
        "checks": {
            "configured_base_branch": configured["payload_base_branch"] == "develop/ai-base",
            "configured_default_unchanged": configured["payload_default_branch"] == "master",
            "fallback_base_branch": fallback["payload_base_branch"] == "master",
            "prompt_mentions_configured": "develop/ai-base" in (configured["prompt_base_line"] or ""),
            "restored": restored == "develop/ai-base",
        },
    }
    out["ok"] = all(out["checks"].values())
    (OUT / "payload_result.json").write_text(json.dumps(out, ensure_ascii=False, indent=2))
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
