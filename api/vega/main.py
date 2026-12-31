from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .config import get_settings
from .db import sessionmaker
from .routers import (
    am,
    auth,
    code_stats,
    fine_tune as fine_tune_router,
    groups,
    integrations,
    llm,
    nodes,
    people,
    projects,
    systems,
    requirements,
    runner_api,
    setup,
    status,
    tasks,
    webhooks,
    workbench,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
# httpx 每个请求打一行 INFO（跑 claude / GitLab 时刷屏），只保留告警
logging.getLogger("httpx").setLevel(logging.WARNING)

_LOC_FIELDS = {"body", "query", "path", "header", "cookie"}


def _format_validation_error(exc: RequestValidationError) -> str:
    """422 的 detail 给前端一句中文可读字符串（默认英文数组会被 toast 显示成 [object Object]）。"""
    parts: list[str] = []
    for err in exc.errors():
        loc = [str(x) for x in err.get("loc", ()) if x not in _LOC_FIELDS]
        field = ".".join(loc)
        msg = str(err.get("msg") or "格式不正确")
        parts.append(f"{field}: {msg}" if field else msg)
    return "请求参数不合法：" + "；".join(parts) if parts else "请求参数不合法"


def _cors_config() -> tuple[list[str], bool]:
    """(allow_origins, allow_credentials)。"*" 不能与 credentials 同用（浏览器直接拒），
    只有配了具体白名单才允许携带 cookie。"""
    origins = [o.strip() for o in (get_settings().cors_origins or "*").split(",") if o.strip()]
    if not origins or origins == ["*"]:
        return ["*"], False
    return origins, True


@asynccontextmanager
async def lifespan(app: FastAPI):
    from .auth import bootstrap_admin
    from .db import init_db

    await init_db()
    async with sessionmaker()() as db:
        await bootstrap_admin(db)

        # 集成中心录入的全局 octo bot token：解密后装进进程内缓存
        from . import octo
        from .crypto import decrypt
        from .models import AppSetting

        row = await db.get(AppSetting, "octo_bot_token")
        if row and row.value:
            try:
                octo.set_global_token(decrypt(get_settings().secret_key, row.value))
            except Exception:  # noqa: BLE001
                logging.getLogger(__name__).warning("octo 全局 token 解密失败（VEGA_SECRET_KEY 换过？）")

        # 集成中心录入的 agent-memory proxy 地址：装进进程内 settings
        await am.apply_proxy_url(db)

    # 预热工作台内存缓存（gitlab_event / notify_log 最近窗口）：首次构建要扫最近 2000 条
    # webhook payload，等它完成再就绪，保证部署后首个 /api/workbench 也命中缓存；
    # 超时则转后台继续，期间请求会等同一把锁按需构建，结果一致
    warm = asyncio.create_task(workbench._prewarm_workbench_cache())
    app.state.workbench_warm_task = warm
    try:
        await asyncio.wait_for(asyncio.shield(warm), timeout=15)
    except TimeoutError:
        logging.getLogger(__name__).warning("工作台缓存预热超时，转后台继续")
    sched = None
    if not get_settings().database_url.startswith("sqlite") or _scheduler_wanted():
        from .scheduler import start_scheduler

        start_scheduler()
        sched = True
    yield
    warm = getattr(app.state, "workbench_warm_task", None)
    if warm is not None and not warm.done():
        warm.cancel()
        with suppress(asyncio.CancelledError):
            await warm
    if sched:
        from .scheduler import stop_scheduler

        await stop_scheduler()


def _scheduler_wanted() -> bool:
    import os

    if os.environ.get("VEGA_DISABLE_SCHEDULER"):
        return False
    return True


def create_app() -> FastAPI:
    app = FastAPI(title="经纬AI研发交付平台", version="1.0.0", lifespan=lifespan)
    origins, allow_credentials = _cors_config()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=allow_credentials,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(RequestValidationError)
    async def _on_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": _format_validation_error(exc)})

    @app.exception_handler(Exception)
    async def _on_unhandled_error(request: Request, exc: Exception) -> JSONResponse:
        # 未捕获异常统一回 JSON（默认是 text/plain），带 request_id 关联服务端堆栈
        request_id = uuid.uuid4().hex[:12]
        logging.getLogger("vega.error").exception(
            "未捕获异常 request_id=%s %s %s", request_id, request.method, request.url.path
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "服务器内部错误，请稍后重试", "request_id": request_id},
        )

    for r in (am, auth, people, groups, projects, systems, requirements, tasks, nodes, runner_api, webhooks, integrations, llm, setup, status, workbench, code_stats, fine_tune_router):
        app.include_router(r.router)
    app.include_router(am.panel_router)
    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    # timeout_graceful_shutdown：SSE 是无限流，不设超时的话 SIGTERM 后进程会
    # 永远等连接结束，变成还攥着旧连接发心跳的僵尸 —— 客户端看不出连接已死。
    uvicorn.run(app, host="127.0.0.1", port=8000, timeout_graceful_shutdown=3)
