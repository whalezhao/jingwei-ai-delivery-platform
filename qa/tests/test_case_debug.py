"""调试与「一个用例 = 一条 case」的纯逻辑。

这些函数都不碰数据库：拆文档、校验追加前缀、步骤清单，出错的后果分别是
统计串味、已确认步骤被模型改写、步骤气泡与实际步骤对不上。
"""

import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.ai_case import (
    _finalize,
    extract_yaml,
    steps_of,
    verify_prefix,
)
from app.runner.staging import case_id_from_source_path
from app.yamlcheck import split_cases

MULTI = """beforeEach:
  - gotoUrl: ${BASE_URL}
cases:
  - name: 登录
    steps:
      - aiAct: 打开登录页
      - aiAssert: 出现登录表单
  - name: 搜索
    steps:
      - aiAct: 在搜索框输入 zzz
"""

SINGLE = """beforeEach:
  - gotoUrl: ${BASE_URL}
cases:
  - name: 登录
    steps:
      - aiAct: 打开登录页
      - aiAssert: 出现登录表单
"""


def test_split_cases_keeps_document_level_keys():
    docs = split_cases(MULTI)
    assert len(docs) == 2
    for doc in docs:
        assert "gotoUrl: ${BASE_URL}" in doc
        assert doc.count("- name:") == 1


def test_split_cases_leaves_valid_single_document_alone():
    assert split_cases(SINGLE) == [SINGLE]
    # 语法坏掉时不拆，交给 validate 报错
    assert split_cases("cases: [") == ["cases: ["]


def test_verify_prefix_rejects_rewritten_steps():
    appended = SINGLE.replace(
        "      - aiAssert: 出现登录表单\n", "      - aiAssert: 出现登录表单\n      - aiAct: 输入账号\n"
    )
    assert verify_prefix(SINGLE, appended)
    assert not verify_prefix(SINGLE, SINGLE.replace("打开登录页", "点击登录页"))
    assert not verify_prefix(SINGLE, "cases:\n  - name: 登录\n    steps:\n      - aiAct: 打开登录页\n")


def test_verify_prefix_ignores_empty_current():
    assert verify_prefix("", SINGLE)


def test_debug_source_path_resolves_to_no_case():
    """调试 run 的用例不落 TestCase：文件名不是 UUID，结果落 NULL 而不是撞外键。"""
    assert case_id_from_source_path("/runner/.runs/x/cases/debug.yaml") is None


def test_steps_of_lists_every_step():
    items = steps_of(MULTI)
    assert [item["kind"] for item in items] == ["aiAct", "aiAssert", "aiAct"]
    assert items[0]["case"] == "登录" and items[2]["case"] == "搜索"
    assert items[1]["index"] == 1


def test_finalize_drops_result_when_locked_steps_change():
    reply, yaml_text, violated, diff, steps = _finalize(
        "改好了\n```yaml\n" + SINGLE.replace("打开登录页", "点开登录页") + "```\n",
        SINGLE.replace("打开登录页", "点开登录页"),
        SINGLE,
        "append",
    )
    assert violated and yaml_text is None and not steps
    assert "已丢弃" in reply
    assert diff is None


def test_finalize_reports_diff_on_append():
    appended = SINGLE.replace(
        "      - aiAssert: 出现登录表单\n", "      - aiAssert: 出现登录表单\n      - aiAct: 输入账号\n"
    )
    _reply, yaml_text, violated, diff, steps = _finalize(appended, appended, SINGLE, "append")
    assert not violated and yaml_text == appended
    assert "+      - aiAct: 输入账号" in diff
    assert len(steps) == 3

# 模型经常把用例夹在解释文字中间，且不一定加围栏：这种回复也要能填到右侧

def test_extract_yaml_from_prose_reply():
    reply = """用例说明：
- 覆盖流程：打开首页 → 点击需求池

cases:
  - name: A
    steps:
      - aiAct: 打开首页
      - aiAssert: 出现需求池

以上请确认。"""
    text = extract_yaml(reply)
    assert text is not None
    assert yaml.safe_load(text)["cases"][0]["name"] == "A"


def test_extract_yaml_fence_wins():
    reply = "说明\n```yaml\ncases:\n  - name: B\n    steps:\n      - aiAssert: y\n```\n补充"
    text = extract_yaml(reply)
    assert "name: B" in text


def test_extract_yaml_none_when_no_yaml():
    assert extract_yaml("请提供测试账号和密码。") is None
