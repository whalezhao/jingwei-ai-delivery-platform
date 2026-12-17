"""随 aster 迁移进来的路由必须真的挂在 app 上。

不连库：只取 openapi schema，确认新路由没被漏 include —— 漏挂的接口前端会 404，
而这在纯逻辑测试里看不出来。
"""

from app.main import app

EXPECTED = [
    "/api/systems/{system_id}/case-flows",
    "/api/case-flows/{flow_id}",
    "/api/case-flows/{flow_id}/versions",
    "/api/case-flows/{flow_id}/run",
    "/api/tasks/{task_id}/apply-flow",
    "/api/tasks/{task_id}/case-dependencies",
    "/api/playground/sessions",
    "/api/environments/{environment_id}/datasources",
    "/api/environments/{environment_id}/files",
    "/api/environments/{environment_id}/session-config",
    "/api/systems/{system_id}/openapi/preview",
    "/api/systems/{system_id}/openapi/import",
    "/api/cases/{case_id}/bindings",
    "/api/systems/{system_id}/iterations",
    "/api/systems/{system_id}/tags",
    "/api/tasks/{task_id}/schedule",
    "/api/tasks/{task_id}/signoff",
    "/api/tasks/{task_id}/gate",
    "/api/systems/{system_id}/webhooks",
    "/api/webhook-events",
    "/api/ci/tasks/{task_id}/run",
    "/api/ci/batches/{batch_id}",
    "/api/cases/{case_id}/ai-draft",
    "/api/features/{feature_id}/ai-draft",
    "/api/systems/feature-case-counts",
]


def test_new_routes_registered():
    paths = set(app.openapi()["paths"])
    missing = [path for path in EXPECTED if path not in paths]
    assert missing == [], f"未注册的路由：{missing}"


def test_ci_uses_service_token_header():
    schema = app.openapi()["paths"]["/api/ci/tasks/{task_id}/run"]["post"]
    header_names = {
        item["name"].lower() for item in schema.get("parameters", []) if item["in"] == "header"
    }
    assert "x-vega-service" in header_names
