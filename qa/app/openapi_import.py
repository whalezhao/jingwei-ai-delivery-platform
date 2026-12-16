"""OpenAPI（JSON/YAML）解析和用例生成。

只做 P0 需要的最小映射：一个 operation 一条 apiRequest 用例，tag/路径前缀 → 功能。
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from typing import Any

import yaml

METHODS = ("get", "post", "put", "patch", "delete", "head", "options")


class OpenApiError(ValueError):
    pass


@dataclass(frozen=True)
class Operation:
    id: str
    method: str
    path: str
    summary: str
    description: str
    feature: str
    yaml_text: str
    response_schema: dict | None = None
    negative_yaml: str | None = None
    negative_summary: str | None = None


@dataclass(frozen=True)
class Spec:
    title: str
    version: str | None
    operations: list[Operation]


def load_spec(text: str) -> dict:
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise OpenApiError(f"OpenAPI 解析失败：{exc}") from exc
    if not isinstance(doc, dict):
        raise OpenApiError("OpenAPI 内容不是对象")
    if not isinstance(doc.get("paths"), dict):
        raise OpenApiError("不是有效的 OpenAPI：缺少 paths")
    return doc


def _resolve(doc: dict, node: Any, depth: int = 0) -> Any:
    if not isinstance(node, dict) or depth > 8:
        return node
    ref = node.get("$ref")
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return node
    current: Any = doc
    for part in ref[2:].split("/"):
        if not isinstance(current, dict) or part not in current:
            return node
        current = current[part]
    return _resolve(doc, current, depth + 1)


def _inline_schema(doc: dict, node: Any, depth: int = 0) -> Any:
    node = _resolve(doc, node)
    if not isinstance(node, dict) or depth > 8:
        return node
    result = dict(node)
    properties = result.get("properties")
    if isinstance(properties, dict):
        result["properties"] = {
            key: _inline_schema(doc, value, depth + 1)
            for key, value in properties.items()
        }
    items = result.get("items")
    if items is not None:
        result["items"] = _inline_schema(doc, items, depth + 1)
    return result


def _sample(doc: dict, schema: Any, depth: int = 0) -> Any:
    schema = _resolve(doc, schema)
    if not isinstance(schema, dict) or depth > 6:
        return None
    if "example" in schema:
        return schema["example"]
    if "default" in schema:
        return schema["default"]
    if isinstance(schema.get("enum"), list) and schema["enum"]:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        properties = schema.get("properties") or {}
        return {
            name: _sample(doc, child, depth + 1)
            for name, child in properties.items()
        }
    if kind == "array":
        return []
    if kind in ("integer", "number"):
        return 0
    if kind == "boolean":
        return False
    return ""


def _params(doc: dict, path_item: dict, operation: dict) -> list[dict]:
    rows: list[dict] = []
    for source in (path_item.get("parameters"), operation.get("parameters")):
        for item in source or []:
            resolved = _resolve(doc, item)
            if isinstance(resolved, dict):
                rows.append(resolved)
    return rows


def _feature_name(path: str, tags: Any) -> str:
    if isinstance(tags, list) and tags and isinstance(tags[0], str) and tags[0].strip():
        return tags[0].strip()[:128]
    parts = [part for part in path.split("/") if part and not part.startswith("{")]
    for part in parts:
        if part.lower() not in {"api", "v1", "v2", "v3"}:
            return part[:128]
    return "API"


def _build_operation(doc: dict, method: str, path: str, path_item: dict, raw: dict) -> Operation:
    operation = _resolve(doc, raw) or {}
    if not isinstance(operation, dict):
        operation = {}
    params = _params(doc, path_item, operation)
    headers: dict[str, str] = {}
    query: dict[str, Any] = {}
    required_query: list[str] = []
    required_headers: list[str] = []
    for param in params:
        location = param.get("in")
        name = param.get("name")
        if not isinstance(name, str) or not name:
            continue
        if location == "header":
            headers[name] = str(_sample(doc, param.get("schema") or param))
            if param.get("required"):
                required_headers.append(name)
        elif location == "query":
            query[name] = _sample(doc, param.get("schema") or param)
            if param.get("required"):
                required_query.append(name)

    body: Any = None
    body_schema: dict | None = None
    form: dict[str, Any] | None = None
    request_body = _resolve(doc, operation.get("requestBody"))
    if isinstance(request_body, dict):
        content = request_body.get("content") or {}
        for media_type, media in content.items():
            if not isinstance(media, dict):
                continue
            schema = _resolve(doc, media.get("schema"))
            sample = _sample(doc, schema)
            if media_type == "application/json":
                body = sample
                body_schema = schema if isinstance(schema, dict) else None
                break
            if media_type == "application/x-www-form-urlencoded":
                form = sample if isinstance(sample, dict) else {}
                break

    # Swagger 2 用 parameters[in=body/formData] 表达请求体
    if body is None and form is None:
        for param in params:
            if param.get("in") == "body":
                body_schema = _resolve(doc, param.get("schema"))
                body = _sample(doc, param.get("schema"))
                break
        else:
            form_fields = {
                str(param.get("name")): _sample(doc, param.get("schema") or param)
                for param in params
                if param.get("in") == "formData" and param.get("name")
            }
            if form_fields:
                form = form_fields

    responses = _resolve(doc, operation.get("responses")) or {}
    status = 200
    if isinstance(responses, dict):
        success = [
            int(code)
            for code in responses
            if str(code).isdigit() and 200 <= int(code) < 300
        ]
        if success:
            status = min(success)

    response_schema = None
    if isinstance(responses, dict):
        for code, raw_response in responses.items():
            if not str(code).isdigit() or not (200 <= int(code) < 300):
                continue
            response = _resolve(doc, raw_response) or {}
            content = response.get("content") if isinstance(response, dict) else None
            if isinstance(content, dict):
                for media_type, media in content.items():
                    if "json" in media_type and isinstance(media, dict):
                        response_schema = _inline_schema(doc, media.get("schema"))
                        break
            elif isinstance(response, dict) and response.get("schema") is not None:
                response_schema = _inline_schema(doc, response.get("schema"))
            if response_schema is not None:
                break

    summary = str(operation.get("summary") or operation.get("description") or "").strip()
    if not summary:
        summary = f"{method.upper()} {path}"
    name = summary[:128]
    request: dict[str, Any] = {
        "method": method.upper(),
        "url": path,
        "expect": {"status": status},
    }
    if headers:
        request["headers"] = headers
    if query:
        request["query"] = query
    if form is not None:
        request["form"] = form
    elif body is not None:
        request["json"] = body
    document = {"cases": [{"name": name, "steps": [{"apiRequest": request}]}]}
    negative_yaml = negative_summary = None
    negative_request = copy.deepcopy(request)
    changed = False
    required = (
        body_schema.get("required") if isinstance(body_schema, dict) else None
    )
    if isinstance(required, list) and isinstance(negative_request.get("json"), dict):
        for field in required:
            if field in negative_request["json"]:
                negative_request["json"].pop(field, None)
                changed = True
                break
    if not changed and required_query:
        field = required_query[0]
        if field in (negative_request.get("query") or {}):
            negative_request["query"].pop(field, None)
            changed = True
    if not changed and required_headers:
        field = required_headers[0]
        if field in (negative_request.get("headers") or {}):
            negative_request["headers"].pop(field, None)
            changed = True
    if changed:
        negative_summary = f"{summary[:110]}（缺少必填参数）"
        negative_request["expect"] = {"status": [400, 422]}
        negative_doc = {
            "cases": [
                {
                    "name": negative_summary,
                    "steps": [{"apiRequest": negative_request}],
                }
            ]
        }
        negative_yaml = yaml.safe_dump(negative_doc, allow_unicode=True, sort_keys=False)

    operation_id = str(operation.get("operationId") or f"{method.upper()} {path}")
    return Operation(
        id=operation_id,
        method=method.upper(),
        path=path,
        summary=summary,
        description=str(operation.get("description") or ""),
        feature=_feature_name(path, operation.get("tags")),
        yaml_text=yaml.safe_dump(document, allow_unicode=True, sort_keys=False),
        response_schema=response_schema,
        negative_yaml=negative_yaml,
        negative_summary=negative_summary,
    )


def parse_spec(text: str) -> Spec:
    doc = load_spec(text)
    info = doc.get("info") or {}
    title = str(info.get("title") or "OpenAPI").strip() or "OpenAPI"
    version = info.get("version")
    operations: list[Operation] = []
    seen: set[str] = set()
    for path, raw_item in (doc.get("paths") or {}).items():
        path_item = _resolve(doc, raw_item) or {}
        if not isinstance(path_item, dict):
            continue
        for method in METHODS:
            raw = path_item.get(method)
            if not isinstance(raw, dict):
                continue
            operation = _build_operation(doc, method, str(path), path_item, raw)
            if operation.id in seen:
                continue
            seen.add(operation.id)
            operations.append(operation)
    if not operations:
        raise OpenApiError("OpenAPI 里没有可导入的 operation")
    return Spec(title=title, version=str(version) if version else None, operations=operations)


def capture_names(yaml_text: str) -> list[str]:
    """从用例 YAML 里提取 capture 变量名，供编排绑定使用。"""
    try:
        doc = yaml.safe_load(yaml_text)
    except yaml.YAMLError:
        return []
    names: list[str] = []

    def visit(steps: Any) -> None:
        if not isinstance(steps, list):
            return
        for step in steps:
            if not isinstance(step, dict) or len(step) != 1:
                continue
            node, value = next(iter(step.items()))
            if node == "capture" and isinstance(value, dict):
                name = value.get("name")
                if isinstance(name, str) and name not in names:
                    names.append(name)

    if isinstance(doc, dict):
        for phase in ("beforeAll", "beforeEach", "afterEach"):
            visit(doc.get(phase))
        for case in doc.get("cases") or []:
            if isinstance(case, dict):
                visit(case.get("steps"))
    return names


def _flatten_body(value: Any, prefix: str, output: list[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            if isinstance(item, dict):
                _flatten_body(item, path, output)
            else:
                output.append(path)
    elif prefix:
        output.append(prefix)


def binding_targets(yaml_text: str) -> list[dict]:
    """返回第一条 case 里每个 apiRequest 步骤可绑定的参数目标。"""
    try:
        doc = yaml.safe_load(yaml_text)
    except yaml.YAMLError:
        return []
    cases = doc.get("cases") if isinstance(doc, dict) else None
    if not isinstance(cases, list) or not cases or not isinstance(cases[0], dict):
        return []
    steps = cases[0].get("steps")
    if not isinstance(steps, list):
        return []
    rows: list[dict] = []
    for index, step in enumerate(steps):
        if not isinstance(step, dict) or len(step) != 1:
            continue
        node, value = next(iter(step.items()))
        if node != "apiRequest" or not isinstance(value, dict):
            continue
        existing: dict[str, dict] = {}
        for binding in value.get("bindings") or []:
            if isinstance(binding, dict) and isinstance(binding.get("target"), str):
                existing[binding["target"]] = binding
        url = value.get("url")
        if isinstance(url, str):
            for name in re.findall(r"\{([^}]+)\}", url):
                target = f"path.{name}"
                binding = existing.get(target, {})
                rows.append(
                    {
                        "step": index,
                        "target": target,
                        "current": None,
                        "source": binding.get("source"),
                    }
                )
        for kind, field in (("query", "query"), ("header", "headers")):
            data = value.get(field)
            if isinstance(data, dict):
                for key, current in data.items():
                    target = f"{kind}.{key}"
                    binding = existing.get(target, {})
                    rows.append(
                        {
                            "step": index,
                            "target": target,
                            "current": str(current),
                            "source": binding.get("source"),
                        }
                    )
        body = value.get("json")
        paths: list[str] = []
        _flatten_body(body, "", paths)
        for path in paths:
            target = f"body.{path}"
            binding = existing.get(target, {})
            current = body
            for part in path.split("."):
                current = current.get(part) if isinstance(current, dict) else None
            rows.append(
                {
                    "step": index,
                    "target": target,
                    "current": str(current),
                    "source": binding.get("source"),
                }
            )
    return rows


def apply_bindings(yaml_text: str, bindings: list[dict]) -> str:
    """把绑定写进第一条 case 的 apiRequest.bindings，保留其他内容。"""
    doc = yaml.safe_load(yaml_text)
    cases = doc.get("cases") if isinstance(doc, dict) else None
    if not isinstance(cases, list) or not cases or not isinstance(cases[0], dict):
        raise OpenApiError("这个用例没有可绑定的 steps")
    steps = cases[0].get("steps")
    if not isinstance(steps, list):
        raise OpenApiError("这个用例没有可绑定的 steps")
    grouped: dict[int, list[dict]] = {}
    for item in bindings:
        grouped.setdefault(int(item["step"]), []).append(
            {
                "target": item["target"],
                "source": item["source"],
                **({"prefix": item["prefix"]} if item.get("prefix") else {}),
                **({"suffix": item["suffix"]} if item.get("suffix") else {}),
            }
        )
    for index, step in enumerate(steps):
        if not isinstance(step, dict) or len(step) != 1:
            continue
        node, value = next(iter(step.items()))
        if node != "apiRequest" or not isinstance(value, dict):
            continue
        if index in grouped:
            value["bindings"] = grouped[index]
        else:
            value.pop("bindings", None)
    return yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)

def response_fields(schema: Any, prefix: str = "$") -> list[dict]:
    """把响应 schema 摊平成可绑定的叶子字段。"""
    if not isinstance(schema, dict):
        return []
    kind = schema.get("type")
    properties = schema.get("properties")
    if isinstance(properties, dict) and (kind == "object" or properties):
        fields: list[dict] = []
        for key, child in properties.items():
            path = f"{prefix}.{key}"
            if isinstance(child, dict) and isinstance(child.get("properties"), dict):
                fields.extend(response_fields(child, path))
            else:
                fields.append({"path": path, "label": path[2:]})
        return fields
    if kind == "array":
        return [{"path": prefix, "label": prefix[2:] or "array"}]
    return []


def field_name(path: str) -> str:
    raw = path.split(".")[-1]
    raw = re.sub(r"[^A-Za-z0-9_]", "_", raw).strip("_").upper()
    if not raw:
        raw = "VALUE"
    if raw[0].isdigit():
        raw = f"V_{raw}"
    return raw[:64]


def add_capture(yaml_text: str, step_index: int, name: str, jsonpath: str) -> str:
    """给指定 apiRequest 步骤写入一个响应 capture。"""
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$", name):
        raise OpenApiError(f"变量名不合法：{name}")
    doc = yaml.safe_load(yaml_text)
    cases = doc.get("cases") if isinstance(doc, dict) else None
    if not isinstance(cases, list) or not cases or not isinstance(cases[0], dict):
        raise OpenApiError("上游用例没有可写入的 steps")
    steps = cases[0].get("steps")
    if not isinstance(steps, list) or step_index >= len(steps):
        raise OpenApiError("上游用例的步骤不存在")
    step = steps[step_index]
    if not isinstance(step, dict) or "apiRequest" not in step:
        raise OpenApiError("上游步骤不是 apiRequest")
    value = step["apiRequest"]
    if not isinstance(value, dict):
        raise OpenApiError("上游 apiRequest 结构不合法")
    capture = value.get("capture")
    if not isinstance(capture, dict):
        capture = {}
    capture[name] = jsonpath
    value["capture"] = capture
    return yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)
