"""部署触发的通知文案（纯逻辑，不依赖数据库）。"""

from types import SimpleNamespace

from app.notify import _TRIGGER, build_started_text

SYSTEM = SimpleNamespace(id=1, name="用户中心", group_id=10)


def test_trigger_enum_has_deployment_and_label():
    # CheckConstraint 加了 deployment，文案表必须同步，否则批次消息会退化成裸值
    for kind in ("manual", "regression", "rerun", "requirement", "deployment"):
        assert kind in _TRIGGER
    assert _TRIGGER["deployment"] == "部署触发"


def test_started_text_renders_deployment_label():
    batch = SimpleNamespace(name="REQ-TEST-001 登录", environment_name="测试环境", trigger="deployment")
    text = build_started_text(batch, [(SYSTEM, [SimpleNamespace()])])
    assert "部署触发" in text
    assert "测试环境" in text


def test_manual_run_only_online_unless_admin():
    """手工发起测试：非管理员仅 online（不因 confirmed 提前放开）；管理员可强制。"""
    from app.api.requirement_tests import manual_run_denied

    for st in ("pool", "claimed", "planned", "confirmed", "archived"):
        assert manual_run_denied(st, False) is True
        assert manual_run_denied(st, True) is False
    assert manual_run_denied("online", False) is False


def test_deploy_internal_run_allows_confirmed_and_online():
    """部署触发内部入口：允许 confirmed（Vega 已保证全部任务合入）与 online。"""
    from app.api.requirement_tests import deploy_run_denied

    assert deploy_run_denied("confirmed") is False
    assert deploy_run_denied("online") is False
    for st in ("pool", "claimed", "planned", "archived"):
        assert deploy_run_denied(st) is True