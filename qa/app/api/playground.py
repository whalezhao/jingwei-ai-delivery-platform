"""Midscene Playground 调试会话（项目成员）。

调试台里要看到「这条步骤之前发生了什么」：调用方把手里的用例 YAML、用例下标和
目标步骤号一起传进来，后端把到目标步骤为止的提示词抽出来交给调试台，由
Playground 自己的 agent 在同一个浏览器里依次执行。

会话分配在调试容器池里：每个容器若干槽位，槽位独占浏览器和 UI 端口；
UI 端口前面有网关校验会话 token，关闭/心跳/状态都按带签名的会话 id 路由。

Vega 适配：
- 作用域是 Vega 的 project（整数 id），没有团队维度；释放权限 = 本人或平台管理员。
- 调试容器由部署侧提供（`PLAYGROUND_POOL`），未配置时所有调试路由返回 503。
- Vega 的模型配置是系统级（SystemModelConfig），调试会话按项目分配：按项目下的
  系统取一份完整配置，用与 worker 相同的字段映射注入模型环境；系统配置为底，
  环境变量里的 `MIDSCENE_*` 显式覆盖。缺配置或缺字段时不注入，容器沿用部署侧
  环境变量。
"""

import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

import httpx
import yaml
from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..browser_proxy import resolve_browser_proxy
from ..config import get_settings
from ..datasources import load_environment_data_sources
from ..deps import CurrentPerson, DbSession, project_system_ids, require_project_access
from ..environments import load_environment_variables
from ..modelconfig import row_configured, system_model_overrides
from ..models import (
    Project,
    ProjectEnvironment,
    ProjectFile,
    ProjectSessionConfig,
    SystemModelConfig,
)
from ..project_files import resolve_storage_path
from ..runner import session as session_mod
from ..runner import staging
from ..session_prepare import ensure_session

router = APIRouter(tags=["playground"])

_MAX_PREFIX_YAML = 300_000
_MAX_DEBUG_FILE_BYTES = 20 * 1024 * 1024

_PROMPT_NODES = {
    "aiAct",
    "aiAssert",
    "aiWaitFor",
    "aiQuery",
    "aiTap",
    "aiInput",
    "aiScroll",
    "aiHover",
    "aiDoubleClick",
    "aiRightClick",
    "aiMiddleClick",
    "aiClearInput",
    "aiLongPress",
    "aiPinch",
    "aiDragAndDrop",
    "aiLocate",
}
_PARAM_NODES = {"setViewportSize"}


class PlaygroundSessionIn(BaseModel):
    project_id: int
    environment_id: uuid.UUID | None = None
    url: str | None = None
    prefix_yaml: str | None = None
    case_index: int | None = Field(default=None, ge=0)
    step_no: int | None = Field(default=None, ge=1)
    # 同一个用例/草稿的标识：重复点调试时复用上一次未结束的会话
    context_key: str | None = None


def _model_env(
    variables: dict[str, str], overrides: dict[str, str] | None = None
) -> dict[str, str]:
    """调试容器的模型环境：系统级模型配置为底，环境里显式配置的 MIDSCENE_* 覆盖。"""
    env = dict(overrides or {})
    env.update({key: value for key, value in variables.items() if key.startswith("MIDSCENE")})
    return env


async def _project_model_env(
    db, project_id: int, variables: dict[str, str]
) -> dict[str, str]:
    """按项目关联的系统读取模型配置，生成调试容器模型环境。

    项目关联多个系统时取必填项齐全、system_id 最小的那个；没有完整配置时不注入，
    沿用容器/全局默认（不报错）。
    """
    overrides: dict[str, str] = {}
    system_ids = await project_system_ids(db, project_id)
    if system_ids:
        configs = (
            await db.execute(
                select(SystemModelConfig)
                .where(SystemModelConfig.system_id.in_(system_ids))
                .order_by(SystemModelConfig.system_id)
            )
        ).scalars()
        complete = next((row for row in configs if row_configured(row)), None)
        overrides = system_model_overrides(complete)
    return _model_env(variables, overrides)


# 调试台容器池：每个容器单会话槽位，后端按空闲槽位分配
_pool_lock = asyncio.Lock()


def _pool_members() -> list[tuple[int, int]]:
    """(控制端口, UI 端口基数) 列表。"""
    members: list[tuple[int, int]] = []
    for item in get_settings().playground_pool.split(","):
        item = item.strip()
        if not item:
            continue
        control_text, _, ui_text = item.partition(":")
        try:
            control = int(control_text)
            ui_base = int(ui_text) if ui_text else control - 1
        except ValueError:
            continue
        members.append((control, ui_base))
    return members


def _require_pool() -> list[tuple[int, int]]:
    members = _pool_members()
    if not members:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "调试台未配置：部署侧需要提供调试容器池并设置 PLAYGROUND_POOL",
        )
    return members


async def _call_control(
    port: int,
    method: str,
    path: str,
    payload: dict | None = None,
    timeout: float = 60,
) -> dict:
    settings = get_settings()
    url = f"http://{settings.playground_host}:{port}{path}"
    headers = (
        {"x-playground-token": settings.playground_token}
        if settings.playground_token
        else None
    )
    try:
        # 内网调用不走环境代理：容器里的 HTTP_PROXY/NO_PROXY 可能指向
        # 不可达的地址，httpx 解析 NO_PROXY 里的 IPv6 写法还会直接抛错
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            response = await client.request(method, url, json=payload, headers=headers)
            response.raise_for_status()
            return response.json()
    except httpx.HTTPError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"调试台服务不可用：{exc}",
        ) from exc


async def _pool_states() -> list[tuple[int, int, list[dict]]]:
    """(容器下标, 控制端口, 槽位列表)。连不上的容器直接跳过。"""
    states: list[tuple[int, int, list[dict]]] = []
    for index, (port, _) in enumerate(_pool_members()):
        try:
            data = await _call_control(port, "GET", "/sessions")
        except HTTPException:
            continue
        states.append((index, port, data.get("slots") or []))
    return states


class _LoginRunner:
    """把「跑一条会话用例」转发给调试容器。

    API 镜像里没有 Node/Chromium，登录用例只能在调试容器里跑；容器的控制服务
    起一个无数据库依赖的 Python 进程，复用 worker 的 staging/execute/parsers。
    storageState 走响应内容回传，不依赖 API 与容器共享路径。
    """

    def __init__(
        self,
        *,
        project_id: int,
        base_url: str | None,
        proxy: str | None,
        plain_vars: dict[str, str],
        secret_vars: dict[str, str],
        model_env: dict[str, str],
        data_sources: dict[str, dict],
        timeout_seconds: float,
    ) -> None:
        self.project_id = project_id
        self.base_url = base_url
        self.proxy = proxy
        self.plain_vars = plain_vars
        self.secret_vars = secret_vars
        self.model_env = model_env
        self.data_sources = data_sources
        self.timeout_seconds = timeout_seconds
        # 整个「确保会话可用」是一次 HTTP 请求（反向代理 300 秒就断），
        # 登录用例 + 检查用例 + 重试共享同一个预算，不能每条用例各给一份。
        self.deadline = time.monotonic() + timeout_seconds

    async def __call__(
        self, *, case, session_state: Path | None, save_path: Path | None
    ) -> tuple[bool, str | None]:
        remaining = self.deadline - time.monotonic()
        if remaining <= 5:
            return False, f"登录会话准备超时（超过 {int(self.timeout_seconds)} 秒）"
        body = {
            "caseId": str(case.id),
            "caseYaml": case.yaml_content,
            "projectId": str(self.project_id),
            "baseUrl": self.base_url,
            "variables": self.plain_vars,
            "secretEnv": self.secret_vars,
            "modelEnv": self.model_env,
            "dataSources": self.data_sources,
            "proxy": self.proxy,
            "wantStorage": save_path is not None,
            "timeoutMs": int(remaining * 1000),
        }
        if session_state is not None:
            try:
                body["storageState"] = json.loads(
                    session_state.read_text(encoding="utf-8")
                )
            except (OSError, json.JSONDecodeError) as exc:
                return False, f"读取登录会话缓存失败：{exc}"

        last_error = "没有可用的调试容器"
        for port, _ in _pool_members():
            remaining = self.deadline - time.monotonic()
            if remaining <= 5:
                break
            body["timeoutMs"] = int(remaining * 1000)
            try:
                data = await _call_control(
                    port,
                    "POST",
                    "/login-session",
                    body,
                    # 容器到点会自己杀掉用例并回一行 JSON，这里多留一点读响应的时间
                    timeout=remaining + 15,
                )
            except HTTPException as exc:
                # 容器可能在忙/重启，换下一个；都不行时把最后一个原因带回去
                last_error = str(exc.detail)
                continue
            if save_path is not None and data.get("storageState"):
                try:
                    save_path.parent.mkdir(parents=True, exist_ok=True)
                    save_path.write_text(
                        json.dumps(data["storageState"], ensure_ascii=False),
                        encoding="utf-8",
                    )
                except OSError as exc:
                    return False, f"写入登录会话缓存失败：{exc}"
            if not data.get("ok"):
                return False, data.get("error") or "登录用例执行失败"
            if save_path is not None and not session_mod.is_readable_storage_state(
                save_path
            ):
                return False, "登录用例执行了，但没有生成可用的 storageState"
            return True, None
        return False, f"调试容器不可用，无法准备登录会话：{last_error}"


def _signature(person_id: int, control_id: str) -> str:
    secret = get_settings().vega_secret_key.encode()
    return hmac.new(
        secret, f"{person_id}:{control_id}".encode(), hashlib.sha256
    ).hexdigest()[:16]


def _session_id(person_id: int, index: int, control_id: str) -> str:
    return f"{index}:{control_id}:{_signature(person_id, control_id)}"


def _session_target(session_id: str, person: CurrentPerson) -> tuple[int, str]:
    """解析 `容器下标:控制会话 id:签名`，并校验签名属于当前用户。"""
    index_text, _, rest = session_id.partition(":")
    control_id, _, signature = rest.rpartition(":")
    members = _require_pool()
    try:
        index = int(index_text)
    except ValueError:
        index = -1
    if (
        index < 0
        or index >= len(members)
        or not control_id
        or not hmac.compare_digest(signature, _signature(person.id, control_id))
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "调试会话不存在")
    return members[index][0], control_id


def _public_host(request: Request) -> str:
    settings = get_settings()
    configured = settings.playground_public_host
    if configured:
        return str(configured)
    host = request.headers.get("host") or ""
    if host.startswith("["):
        return host.split("]")[0] + "]"
    name = host.split(":")[0]
    return name or "127.0.0.1"


_VAR_RE = re.compile(r"\$\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}|\$\{([^{}]+)\}")


def _substitute(value: object, variables: dict[str, str]) -> object:
    if isinstance(value, str):

        def repl(match: re.Match) -> str:
            key = match.group(1) or match.group(2) or ""
            return variables.get(key, match.group(0))

        return _VAR_RE.sub(repl, value)
    if isinstance(value, list):
        return [_substitute(item, variables) for item in value]
    if isinstance(value, dict):
        return {key: _substitute(item, variables) for key, item in value.items()}
    return value


def _prompt_item(node: str, value: object) -> dict:
    if isinstance(value, str):
        prompt = value
        params = None
    elif isinstance(value, dict):
        raw = value.get("prompt")
        # 结构化 prompt（带参考图）取文本部分；调试台 /execute 只发文本，
        # 参考图仍会在正式执行器里生效
        prompt = raw.get("prompt") if isinstance(raw, dict) else raw
        params = None if isinstance(raw, dict) else value
    else:
        prompt = None
        params = None
    if isinstance(prompt, str) and prompt.strip():
        item: dict = {"node": node, "type": node, "prompt": prompt}
        if params:
            item["params"] = params
        return item
    return {
        "node": node,
        "type": "skip",
        "reason": f"节点 {node} 不能作为提示词在调试台重放",
    }


def _replay_prompts(yaml_text: str, case_index: int, step_no: int) -> list[dict]:
    """从第一步重放到目标步骤的提示词（beforeAll + beforeEach + 前序 + 目标步）。"""
    if len(yaml_text) > _MAX_PREFIX_YAML:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "用例 YAML 太大，无法调试")
    try:
        doc = yaml.safe_load(yaml_text)
    except yaml.YAMLError as exc:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, f"用例 YAML 解析失败：{exc}"
        ) from exc
    if not isinstance(doc, dict):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "用例 YAML 不是对象")
    cases = doc.get("cases")
    if not isinstance(cases, list) or not 0 <= case_index < len(cases):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "找不到要调试的用例")
    case = cases[case_index]
    if not isinstance(case, dict):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "用例结构不正确")
    steps = case.get("steps")
    steps = steps if isinstance(steps, list) else []
    lifecycle = (doc.get("beforeAll") or []) + (doc.get("beforeEach") or [])
    if not isinstance(lifecycle, list):
        lifecycle = []
    source = [*lifecycle, *steps[:step_no]]

    items: list[dict] = []
    for step in source:
        if not isinstance(step, dict) or not step:
            continue
        node, value = next(iter(step.items()))
        if node == "gotoUrl":
            continue
        if node == "sleep" and isinstance(value, dict) and value.get("ms"):
            items.append({"node": node, "type": "sleep", "ms": value["ms"]})
            continue
        if node == "upload" and isinstance(value, dict):
            items.append(
                {
                    "node": node,
                    "type": "upload",
                    "prompt": value.get("prompt") or "选择文件并上传",
                    "file": value.get("file"),
                    "files": value.get("files"),
                }
            )
            continue
        if node in _PROMPT_NODES:
            items.append(_prompt_item(node, value))
            continue
        if node in _PARAM_NODES and isinstance(value, dict):
            items.append({"node": node, "type": node, "params": value})
            continue
        items.append(
            {
                "node": node,
                "type": "skip",
                "reason": f"节点 {node} 需要在执行器里执行，调试台已跳过",
            }
        )
    return items


async def _file_payload(
    db: DbSession, env_row: ProjectEnvironment | None, items: list[dict]
) -> list[dict]:
    """把 upload 引用的测试文件带进会话容器。"""
    keys: set[str] = set()
    for item in items:
        if item.get("type") != "upload":
            continue
        file_key = item.get("file")
        if isinstance(file_key, str) and file_key.strip():
            keys.add(file_key.strip())
        file_keys = item.get("files")
        if isinstance(file_keys, list):
            keys.update(
                key.strip()
                for key in file_keys
                if isinstance(key, str) and key.strip()
            )
    if not keys or env_row is None:
        return []

    rows = list(
        (
            await db.execute(
                select(ProjectFile).where(
                    ProjectFile.environment_id == env_row.id,
                    ProjectFile.key.in_(keys),
                )
            )
        ).scalars()
    )
    settings = get_settings()
    payload: list[dict] = []
    for row in rows:
        path = resolve_storage_path(settings.assets_path, row.storage_path)
        try:
            content = path.read_bytes()
        except OSError:
            continue
        if len(content) > _MAX_DEBUG_FILE_BYTES:
            continue
        payload.append(
            {
                "key": row.key,
                "filename": row.original_name,
                "content": base64.b64encode(content).decode("ascii"),
            }
        )
    return payload


def _attach_staged_files(items: list[dict], staged: dict[str, str]) -> list[dict]:
    result: list[dict] = []
    for item in items:
        if item.get("type") != "upload":
            result.append(item)
            continue
        keys = item.get("files") or ([item["file"]] if item.get("file") else [])
        paths = [staged.get(key) for key in keys if staged.get(key)]
        if keys and len(paths) == len(keys):
            result.append(
                {
                    "node": item.get("node") or "upload",
                    "type": "aiAct",
                    "prompt": item.get("prompt"),
                    # fileChooserAllowedDir 是 midscene 给「模型自己调 registerFileChooserAccept」
                    # 这条兜底路径准备的目录白名单；不给的话模型一旦走那条路就会报
                    # 「requires aiAct option fileChooserAllowedDir」，表现为调试台上传必失败。
                    "params": {
                        "fileChooserAccept": paths,
                        "fileChooserAllowedDir": str(
                            Path(os.path.commonpath([str(Path(p).parent) for p in paths]))
                        ),
                    },
                }
            )
        else:
            result.append(
                {
                    "node": item.get("node") or "upload",
                    "type": "skip",
                    "reason": "测试文件未准备好，调试台已跳过上传",
                }
            )
    return result


def _find_reusable_session(
    states: list[tuple[int, int, list[dict]]],
    person_id: int,
    context_key: str | None,
) -> tuple[int, int, dict] | None:
    """同一用户、同一用例还开着的会话：重复点调试时直接复用它。"""
    if not context_key:
        return None
    candidates: list[tuple[int, int, dict]] = []
    for index, port, slots in states:
        for slot in slots:
            if (
                slot.get("owner") == str(person_id)
                and slot.get("context") == context_key
                and slot.get("status") in ("starting", "ready")
                and slot.get("id")
                and slot.get("token")
            ):
                candidates.append((index, port, slot))
    ready = [item for item in candidates if item[2].get("status") == "ready"]
    return (ready or candidates)[0] if candidates else None


async def _can_release(db: DbSession, person: CurrentPerson, slot: dict) -> bool:
    """本人可释放自己的；平台管理员可释放全部。Vega 没有团队维度。"""
    _ = db
    if not slot.get("id"):
        return False
    if slot.get("owner") == str(person.id):
        return True
    return bool(person.is_admin)


def _debugger_state(slots: list[dict]) -> list[dict]:
    """控制服务槽位 → 状态页条目。"""
    result: list[dict] = []
    for item in slots:
        raw = item.get("status")
        if raw in ("starting", "ready"):
            value = "busy"
        elif raw == "failed":
            value = "failed"
        else:
            value = "idle"
        result.append(
            {
                "slot": item.get("slot"),
                "id": item.get("id"),
                "project_id": item.get("project_id"),
                "ui_port": item.get("uiPort"),
                "status": value,
                "label": item.get("label"),
                "started_at": item.get("startedAt"),
                "error": item.get("error"),
                "owner": item.get("owner"),
            }
        )
    return result


async def _prepare_storage_state(
    *,
    db,
    project: Project,
    env_row: ProjectEnvironment | None,
    base_url: str | None,
    proxy: str | None,
    plain_vars: dict[str, str],
    secret_vars: dict[str, str],
    model_env: dict[str, str],
    settings,
) -> dict | None:
    """环境开了登录会话保持时，先确保 storageState 可用。

    返回内容直接随调试会话 payload 传给浏览器；没开就返回 None（行为完全不变）。
    登录失败要抛错 —— 不能静默开一个未登录的调试浏览器。
    """
    if env_row is None:
        return None
    session_config = await db.get(ProjectSessionConfig, env_row.id)
    if (
        session_config is None
        or not session_config.enabled
        or session_config.login_case_id is None
    ):
        return None
    runner = _LoginRunner(
        project_id=project.id,
        base_url=base_url,
        proxy=proxy,
        plain_vars=plain_vars,
        secret_vars=secret_vars,
        model_env=model_env,
        data_sources=await load_environment_data_sources(db, env_row.id),
        timeout_seconds=settings.playground_session_prepare_seconds,
    )
    path, _refreshed, error = await ensure_session(
        db=db,
        project_id=project.id,
        env_row=env_row,
        base_url=base_url,
        runner=runner,
        runner_root=settings.runner_path,
    )
    # 登录已经花掉了时间，会话状态要独立于后面「有没有空闲槽位」的结果
    await db.commit()
    if error:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, f"登录会话准备失败：{error}"
        )
    if path is None:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            f"登录会话缓存不可读：{exc}",
        ) from exc


@router.post("/api/playground/sessions")
async def create_playground_session(
    body: PlaygroundSessionIn, request: Request, person: CurrentPerson, db: DbSession
) -> dict:
    _require_pool()
    await require_project_access(db, body.project_id, person)
    project = await db.get(Project, body.project_id)
    if project is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "项目不存在")

    env_row: ProjectEnvironment | None = None
    if body.environment_id is not None:
        env_row = await db.get(ProjectEnvironment, body.environment_id)
        if env_row is None or env_row.project_id != project.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "环境不存在")

    base_url = (body.url or "").strip() or (env_row.base_url if env_row else None)
    if not base_url:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "调试会话需要被测地址：请选择环境或直接填写 URL"
        )
    proxy = resolve_browser_proxy(base_url)

    prompts: list[dict] = []
    if body.prefix_yaml is not None:
        if body.case_index is None or body.step_no is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "缺少要调试的用例或步骤")
        prompts = _replay_prompts(body.prefix_yaml, body.case_index, body.step_no)

    variables: dict[str, str] = {}
    plain_vars: dict[str, str] = {}
    secret_vars: dict[str, str] = {}
    if env_row is not None:
        plain_vars, secret_vars = await load_environment_variables(db, env_row.id)
        variables.update(plain_vars)
        variables.update(secret_vars)
        if env_row.base_url:
            variables["BASE_URL"] = env_row.base_url
    prompts = [
        substituted
        for substituted in (_substitute(item, variables) for item in prompts)
        if isinstance(substituted, dict)
    ]

    model_env = await _project_model_env(db, project.id, {**plain_vars, **secret_vars})
    file_rows = await _file_payload(db, env_row, prompts)
    cache_dir = staging.shared_cache_dir(get_settings().runner_path, project.id)

    payload = {
        "env": model_env,
        "baseUrl": base_url,
        "proxy": proxy,
        "headless": True,
        "label": f"{project.name} / {person.name}",
        "owner": str(person.id),
        "files": file_rows,
        "cacheDir": str(cache_dir),
        "context": body.context_key or None,
        "projectId": str(project.id),
    }
    public_host = _public_host(request)
    settings = get_settings()
    async with _pool_lock:
        states = await _pool_states()

        reusable = _find_reusable_session(states, person.id, body.context_key)
        if reusable is not None:
            index, _port, slot = reusable
            return {
                "ok": True,
                "existing": True,
                "replay": None,
                "session": {
                    "id": _session_id(person.id, index, slot["id"]),
                    "url": (
                        f"http://{public_host}:{slot['uiPort']}/"
                        f"?qa_token={quote(slot['token'], safe='')}"
                    ),
                },
            }

        owned_slots = [
            {
                "container": index,
                "slot": slot.get("slot"),
                "label": slot.get("label"),
                "status": slot.get("status"),
            }
            for index, _port, slots in states
            for slot in slots
            if slot.get("owner") == str(person.id)
            and slot.get("status") in ("starting", "ready")
        ]
        if len(owned_slots) >= max(1, settings.playground_max_sessions_per_user):
            detail = "、".join(
                f"容器#{item['container'] + 1} 槽位#{int(item['slot']) + 1}"
                for item in owned_slots
                if item.get("slot") is not None
            )
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                f"你已经有 {len(owned_slots)} 个调试会话在运行"
                + (f"（{detail}）" if detail else "")
                + "，请先关闭后再试",
            )

    # 开新浏览器之前先确保登录会话可用。登录用例可能跑几十秒到几分钟，
    # 放在池锁外面，别把别人开调试也堵住。
    storage_state = await _prepare_storage_state(
        db=db,
        project=project,
        env_row=env_row,
        base_url=base_url,
        proxy=proxy,
        plain_vars=plain_vars,
        secret_vars=secret_vars,
        model_env=model_env,
        settings=settings,
    )
    if storage_state is not None:
        payload["storageState"] = storage_state

    async with _pool_lock:
        states = await _pool_states()
        # 先挑空闲槽位最多的容器，避免所有人堆在第一个容器
        states.sort(
            key=lambda item: -sum(
                1 for slot in item[2] if slot.get("status") in ("idle", "failed")
            )
        )
        for index, port, slots in states:
            if not any(slot.get("status") in ("idle", "failed") for slot in slots):
                continue
            try:
                created = await _call_control(port, "POST", "/sessions", payload)
            except HTTPException:
                continue
            ui_port = created.get("uiPort")
            control_id = created.get("id")
            token = created.get("token")
            if not ui_port or not control_id or not token:
                continue
            staged = created.get("files") or {}
            replay = _attach_staged_files(prompts, staged)
            return {
                "ok": True,
                "replay": {"prompts": replay} if replay else None,
                "session": {
                    "id": _session_id(person.id, index, control_id),
                    "url": (
                        f"http://{public_host}:{ui_port}/"
                        f"?qa_token={quote(token, safe='')}"
                    ),
                },
            }
    raise HTTPException(
        status.HTTP_429_TOO_MANY_REQUESTS,
        "调试槽位都满了或调试器离线，请稍后再试",
    )


@router.post("/api/playground/sessions/release-mine")
async def release_my_sessions(person: CurrentPerson, db: DbSession) -> dict:
    """普通成员看不到调试器页，需要一个自救入口：释放自己遗留的调试会话。"""
    _ = db
    released = 0
    for _index, (port, _ui) in enumerate(_require_pool()):
        try:
            data = await _call_control(port, "GET", "/sessions")
        except HTTPException:
            continue
        for slot in data.get("slots") or []:
            if slot.get("owner") == str(person.id) and slot.get("id"):
                await _call_control(
                    port,
                    "DELETE",
                    f"/sessions/{quote(slot['id'], safe='')}",
                )
                released += 1
    return {"released": released}


async def _current_on(port: int, control_id: str) -> dict | None:
    data = await _call_control(port, "GET", "/sessions")
    for slot in data.get("slots") or []:
        if slot.get("id") == control_id:
            return slot
    return None


@router.get("/api/playground/sessions/{session_id}")
async def playground_session_status(
    session_id: str, person: CurrentPerson, db: DbSession
) -> dict:
    _ = db
    port, control_id = _session_target(session_id, person)
    current = await _current_on(port, control_id)
    if current is None:
        return {"status": "idle", "error": None, "startedAt": None}
    return {
        "status": current.get("status"),
        "error": current.get("error"),
        "startedAt": current.get("startedAt"),
    }


@router.post("/api/playground/sessions/{session_id}/keepalive")
async def playground_keepalive(
    session_id: str, person: CurrentPerson, db: DbSession
) -> dict:
    _ = db
    port, control_id = _session_target(session_id, person)
    if await _current_on(port, control_id) is None:
        return {"ok": True, "active": False}
    return await _call_control(
        port,
        "POST",
        f"/sessions/{quote(control_id, safe='')}/keepalive",
    )


@router.post("/api/playground/sessions/{session_id}/completed")
async def playground_session_completed(
    session_id: str, person: CurrentPerson, db: DbSession
) -> dict:
    """重放已经跑完：通知容器开始完成超时计时。"""
    _ = db
    port, control_id = _session_target(session_id, person)
    if await _current_on(port, control_id) is None:
        return {"ok": True}
    return await _call_control(
        port,
        "POST",
        f"/sessions/{quote(control_id, safe='')}/completed",
    )


@router.delete("/api/playground/sessions/{session_id}")
async def close_playground_session(
    session_id: str, person: CurrentPerson, db: DbSession
) -> dict:
    _ = db
    port, control_id = _session_target(session_id, person)
    if await _current_on(port, control_id) is not None:
        await _call_control(port, "DELETE", f"/sessions/{quote(control_id, safe='')}")
    return {"ok": True}


@router.get("/api/playground/pool")
async def playground_pool(person: CurrentPerson, db: DbSession) -> dict:
    members = _require_pool()
    settings = get_settings()
    per_container = max(1, settings.playground_slots)
    debuggers: list[dict] = []
    recent: list[dict] = []
    for index, (port, ui_base) in enumerate(members):
        try:
            data = await _call_control(port, "GET", "/sessions")
            raw_slots = data.get("slots") or []
        except HTTPException as exc:
            for slot in range(per_container):
                debuggers.append(
                    {
                        "container": index,
                        "slot": slot,
                        "control_port": port,
                        "ui_port": ui_base + slot,
                        "status": "offline",
                        "label": None,
                        "started_at": None,
                        "error": str(exc.detail),
                        "duration_ms": None,
                        "owner": None,
                        "project_id": None,
                        "can_release": False,
                    }
                )
            continue
        for item in _debugger_state(raw_slots):
            started = item.get("started_at")
            duration = None
            if item["status"] == "busy" and started:
                try:
                    normalized = (
                        started[:-1] + "+00:00" if started.endswith("Z") else started
                    )
                    start = datetime.fromisoformat(normalized)
                    duration = int((datetime.now(UTC) - start).total_seconds() * 1000)
                except ValueError:
                    duration = None
            debuggers.append(
                {
                    "container": index,
                    "slot": item["slot"],
                    "control_port": port,
                    "ui_port": item["ui_port"],
                    "status": item["status"],
                    "label": item["label"],
                    "started_at": started,
                    "error": item["error"],
                    "duration_ms": duration,
                    "owner": item["owner"],
                    "project_id": item.get("project_id"),
                    "can_release": await _can_release(db, person, item),
                }
            )
        try:
            hist = await _call_control(port, "GET", "/history")
            for entry in hist.get("history") or []:
                recent.append({**entry, "container": index})
        except HTTPException:
            continue
    recent.sort(key=lambda item: item.get("startedAt") or "", reverse=True)
    return {
        "total": len(debuggers),
        "busy": sum(1 for item in debuggers if item["status"] == "busy"),
        "idle": sum(1 for item in debuggers if item["status"] == "idle"),
        "offline": sum(1 for item in debuggers if item["status"] == "offline"),
        "debuggers": debuggers,
        "recent": recent[:20],
    }


@router.post("/api/playground/pool/{container}/{slot}/release")
async def release_pool_slot(
    container: int, slot: int, person: CurrentPerson, db: DbSession
) -> dict:
    members = _require_pool()
    if container < 0 or container >= len(members):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "调试器不存在")
    port = members[container][0]
    data = await _call_control(port, "GET", "/sessions")
    for item in data.get("slots") or []:
        if item.get("slot") == slot and item.get("id"):
            if not await _can_release(db, person, item):
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN,
                    "只能释放自己的调试会话，或你所管理项目的会话",
                )
            await _call_control(
                port, "DELETE", f"/sessions/{quote(item['id'], safe='')}"
            )
            return {"ok": True}
    return {"ok": True}