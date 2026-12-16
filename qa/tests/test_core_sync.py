"""aster-qa 核心同步的回归测试：身份映射、环境 code、特性树、质量门。

这些是「迁移到经纬」时最容易悄悄漂移的地方：
- 外键一旦指回 aster 的 users/teams，生产库上是跑不起来的（表根本不存在）；
- 环境 code 是外部触发的稳定标识，算法变了会让历史任务对不上环境；
- 特性树的环检测与层级路径错一次就是死循环或错误展开；
- 质量门的排除规则（模型/网络失败的 run 不算产品失败）算错会误报放行。
"""

import uuid
from types import SimpleNamespace

from app.environments import (
    CODE_MAX_LEN,
    DEFAULT_CODE,
    build_environment_code,
    snapshot_environment_code,
)
from app.feature_tree import descendant_ids, path_of, would_cycle
from app.models import Base
from app.quality_gate import gate_result

# 允许 qa_* 表引用的 vega 侧只读表：人员、组、系统、项目、需求
VEGA_TABLES = {"person", "dev_group", "dev_system", "project", "requirement"}


def test_qa_tables_only_reference_vega_readonly_or_qa_tables():
    """身份映射守卫：不允许再出现 aster 的 users/teams/projects 这类外键。"""
    bad: list[str] = []
    for name, table in Base.metadata.tables.items():
        if not name.startswith("qa_"):
            continue
        for fk in table.foreign_keys:
            target = fk.target_fullname.split(".")[0]
            if target.startswith("qa_") or target in VEGA_TABLES:
                continue
            bad.append(f"{name}.{fk.parent.name} -> {target}")
    assert bad == [], f"指向非经纬表的 qa 外键: {bad}"


def test_no_abandoned_aster_platform_tables():
    """aster 自建的身份/令牌/团队表一律不迁。"""
    names = set(Base.metadata.tables)
    for forbidden in (
        "qa_users",
        "qa_teams",
        "qa_team_members",
        "qa_team_api_tokens",
        "qa_api_tokens",
        "qa_user_tokens",
        "qa_oauth_clients",
        "qa_oauth_tokens",
    ):
        assert forbidden not in names


def test_environment_code_is_stable_and_unique():
    assert build_environment_code("默认", set(), is_default=True) == DEFAULT_CODE
    assert build_environment_code("测试环境", set()) == "测试环境"
    # 同名环境不能拿到同一个 code，否则外部按 code 触发会打到别人的环境
    first = build_environment_code("预发", set())
    second = build_environment_code("预发", {first})
    assert second != first
    assert second.startswith("预发")
    long_name = "环" * 200
    assert len(build_environment_code(long_name, set())) <= CODE_MAX_LEN


def test_snapshot_environment_code_only_when_unambiguous():
    a = SimpleNamespace(code="default")
    b = SimpleNamespace(code="default")
    c = SimpleNamespace(code="staging")
    assert snapshot_environment_code({1: a, 2: b}) == "default"
    # 跨项目 code 不一致时留空：给一个只对一半系统成立的标识更糟
    assert snapshot_environment_code({1: a, 2: c}) is None
    assert snapshot_environment_code({}) is None


def test_feature_tree_walk_and_cycle():
    root = uuid.uuid4()
    child = uuid.uuid4()
    grandchild = uuid.uuid4()
    other = uuid.uuid4()
    parent_of = {root: None, child: root, grandchild: child, other: None}
    names = {root: "支付", child: "下单", grandchild: "优惠券", other: "登录"}

    assert descendant_ids(parent_of, [root]) == {root, child, grandchild}
    assert descendant_ids(parent_of, [other]) == {other}
    assert descendant_ids(parent_of, [uuid.uuid4()]) == set()
    assert path_of(parent_of, names, grandchild) == ["支付", "下单", "优惠券"]
    assert would_cycle(parent_of, root, grandchild) is True
    assert would_cycle(parent_of, grandchild, other) is False


def _run(status, *, total=0, passed=0, failed=0, failure_kind=None):
    return {
        "id": uuid.uuid4(),
        "status": status,
        "total": total,
        "passed": passed,
        "failed": failed,
        "not_run": 0,
        "failure_kind": failure_kind,
    }


def test_gate_disabled_and_pending():
    disabled = gate_result(
        enabled=False,
        min_pass_rate=None,
        fail_on_p0=False,
        batch_active=False,
        runs=[_run("succeeded", total=2, passed=2)],
        failed_p0=0,
    )
    assert disabled["status"] == "disabled" and disabled["passed"] is True

    pending = gate_result(
        enabled=True,
        min_pass_rate=0.9,
        fail_on_p0=False,
        batch_active=True,
        runs=[_run("running")],
        failed_p0=0,
    )
    assert pending["status"] == "pending" and pending["passed"] is False


def test_gate_ignores_model_failures_but_flags_product_failures():
    # failure_kind 非空 = 模型/网络问题，不算产品失败
    excluded = gate_result(
        enabled=True,
        min_pass_rate=0.9,
        fail_on_p0=False,
        batch_active=False,
        runs=[
            _run("succeeded", total=4, passed=4),
            _run("failed", total=3, failed=3, failure_kind="model"),
        ],
        failed_p0=0,
    )
    assert excluded["status"] == "passed"
    assert excluded["excluded_runs"] == 1

    failing = gate_result(
        enabled=True,
        min_pass_rate=0.9,
        fail_on_p0=True,
        batch_active=False,
        runs=[_run("failed", total=4, passed=2, failed=2)],
        failed_p0=1,
    )
    assert failing["status"] == "failed"
    assert failing["passed"] is False
    assert any("通过率" in reason for reason in failing["reasons"])
    assert any("P0" in reason for reason in failing["reasons"])


def test_gate_no_data_when_everything_excluded():
    result = gate_result(
        enabled=True,
        min_pass_rate=0.9,
        fail_on_p0=False,
        batch_active=False,
        runs=[_run("failed", total=1, failed=1, failure_kind="model")],
        failed_p0=0,
    )
    assert result["status"] == "no_data"
    assert result["passed"] is False
