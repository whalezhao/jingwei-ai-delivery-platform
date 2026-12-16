"""测试文件、出口代理、OpenAPI 导入、webhook 签名的纯逻辑回归。

都跟「内容进出系统」有关：文件路径越界、代理选错出口、导入生成坏 YAML、
签名算错，都是上线才会暴露的问题。
"""

import uuid
from pathlib import Path

import pytest

from app.browser_proxy import (
    list_proxy_options,
    parse_options,
    parse_routes,
    resolve_browser_proxy,
)
from app.openapi_import import (
    OpenApiError,
    add_capture,
    apply_bindings,
    binding_targets,
    capture_names,
    field_name,
    parse_spec,
    response_fields,
)
from app.project_files import (
    ensure_allowed_suffix,
    project_assets_dir,
    referenced_file_keys,
    resolve_storage_path,
    sanitize_filename,
    storage_relative_path,
    substitute_asset_paths,
    validate_file_key,
)
from app.webhook import join_ids, sign, split_ids

SPEC = """\
openapi: 3.0.0
info:
  title: 订单服务
  version: 1.2.0
paths:
  /api/orders/{orderId}:
    get:
      tags: [订单]
      summary: 查询订单
      parameters:
        - in: path
          name: orderId
          required: true
          schema: {type: string}
        - in: query
          name: withItems
          schema: {type: boolean}
      responses:
        '200':
          content:
            application/json:
              schema:
                type: object
                properties:
                  id: {type: string}
                  buyer:
                    type: object
                    properties:
                      name: {type: string}
  /api/orders:
    post:
      tags: [订单]
      summary: 创建订单
      requestBody:
        content:
          application/json:
            schema:
              type: object
              required: [sku]
              properties:
                sku: {type: string}
                count: {type: integer}
      responses:
        '201': {description: ok}
"""


# ------------------------------------------------------------------ 测试文件


def test_file_key_rules():
    assert validate_file_key(" login_bg ") == "login_bg"
    for bad in ("1abc", "带中文", "a-b", ""):
        with pytest.raises(ValueError):
            validate_file_key(bad)


def test_sanitize_filename_strips_paths():
    assert sanitize_filename("../../etc/passwd") == "passwd"
    assert sanitize_filename("") == "file"
    assert sanitize_filename("a:b*c?.png") == "a_b_c_.png"


def test_blocked_suffixes():
    with pytest.raises(ValueError, match="不支持上传"):
        ensure_allowed_suffix("payload.HTML")
    ensure_allowed_suffix("avatar.png")


def test_storage_path_and_traversal_guard(tmp_path: Path):
    env_id, file_id = uuid.uuid4(), uuid.uuid4()
    rel = storage_relative_path(7, env_id, file_id, "../../x.png")
    assert rel.split("/")[:3] == ["7", str(env_id), str(file_id)]
    assert resolve_storage_path(tmp_path, rel) == (tmp_path / rel).resolve()
    assert project_assets_dir(tmp_path, 7) == tmp_path / "7"
    with pytest.raises(ValueError, match="路径非法"):
        resolve_storage_path(tmp_path, "../../outside.txt")


def test_asset_substitution_and_references():
    yaml_text = """\
cases:
  - name: 上传
    steps:
      - upload: {file: avatar}
      - aiAct:
          prompt:
            images:
              - url: "asset:photo"
"""
    # upload.file 是裸 key；图片类 asset:KEY 引用由正则额外扫出来
    assert referenced_file_keys(yaml_text) == {"avatar", "photo"}
    assert substitute_asset_paths("a asset:avatar b asset:missing", {"avatar": "/tmp/a.png"}) == (
        "a /tmp/a.png b asset:missing"
    )


# ------------------------------------------------------------------ 出口代理


def test_parse_routes_and_options():
    assert parse_routes("*.corp.com=http://10.0.0.1:8080, bad") == [
        ("*.corp.com", "http://10.0.0.1:8080")
    ]
    options = parse_options("vpn:办公网:http://10.0.0.2:3128,bad")
    assert options == [("vpn", "办公网", "http://10.0.0.2:3128")]
    assert list_proxy_options("vpn:办公网:http://10.0.0.2:3128") == [
        {"code": "vpn", "name": "办公网"}
    ]


def test_resolve_proxy_prefers_override_then_routes():
    routes = "*.corp.com=http://10.0.0.1:8080"
    options = "vpn:办公网:http://10.0.0.2:3128"
    assert resolve_browser_proxy(
        "https://a.corp.com/x", routes=routes, options=options
    ) == "http://10.0.0.1:8080"
    assert resolve_browser_proxy(
        "https://a.corp.com/x", "vpn:vpn", routes=routes, options=options
    ) == "http://10.0.0.2:3128"
    assert (
        resolve_browser_proxy("https://a.corp.com/x", "http://1.2.3.4:9", routes=routes)
        == "http://1.2.3.4:9"
    )
    assert resolve_browser_proxy("https://other.com/x", routes=routes) is None
    assert resolve_browser_proxy(None, routes=routes) is None


# ------------------------------------------------------------------ OpenAPI


def test_parse_spec_builds_api_request_cases():
    spec = parse_spec(SPEC)
    assert spec.title == "订单服务"
    assert spec.version == "1.2.0"
    assert [item.method for item in spec.operations] == ["GET", "POST"]
    get_op = spec.operations[0]
    assert get_op.feature == "订单"
    assert "apiRequest" in get_op.yaml_text
    assert "orderId" in get_op.yaml_text
    # 响应 schema 摊平后要能绑定到 buyer.name
    assert "$.buyer.name" in {field["path"] for field in response_fields(get_op.response_schema)}
    post_op = spec.operations[1]
    assert post_op.negative_yaml is not None
    assert post_op.negative_summary.endswith("（缺少必填参数）")


def test_parse_spec_errors():
    with pytest.raises(OpenApiError, match="缺少 paths"):
        parse_spec("openapi: 3.0.0")
    with pytest.raises(OpenApiError, match="没有可导入"):
        parse_spec("openapi: 3.0.0\npaths: {}")


def test_binding_roundtrip():
    spec = parse_spec(SPEC)
    case_yaml = spec.operations[1].yaml_text
    targets = binding_targets(case_yaml)
    assert {row["target"] for row in targets} >= {"body.sku", "body.count"}
    bound = apply_bindings(
        case_yaml,
        [{"step": 0, "target": "body.sku", "source": "SKU", "prefix": "pre-"}],
    )
    assert "bindings" in bound and "SKU" in bound
    assert binding_targets(bound)[0]["source"] == "SKU"

    upstream = add_capture(spec.operations[0].yaml_text, 0, "ORDER_ID", "$.id")
    # add_capture 写的是 apiRequest.capture 映射；capture_names 读的是独立的 capture 步骤
    assert "ORDER_ID" in upstream
    assert capture_names(
        "cases:\n  - name: c\n    steps:\n      - capture: {name: TOKEN, jsonPath: $.token}\n"
    ) == ["TOKEN"]
    with pytest.raises(OpenApiError, match="变量名不合法"):
        add_capture(upstream, 0, "1bad", "$.id")


def test_field_name_normalizes():
    assert field_name("$.buyer.name") == "NAME"
    assert field_name("$.2fa") == "V_2FA"
    assert field_name("$.") == "VALUE"


# ------------------------------------------------------------------ webhook 签名


def test_webhook_signature_is_stable():
    body = b'{"event":"ping"}'
    first = sign("s3cret", "1700000000", body)
    assert first == sign("s3cret", "1700000000", body)
    assert first.startswith("sha256=")
    assert first != sign("other", "1700000000", body)


def test_event_list_roundtrip():
    assert split_ids("a, b ,,c") == ["a", "b", "c"]
    assert join_ids(["a", "b", "a"]) == "a,b"