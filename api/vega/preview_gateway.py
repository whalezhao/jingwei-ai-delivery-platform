"""Preview Gateway：把微调预览（runner 容器内 devserver / 后端服务）按独立端口暴露为独立 origin。

设计（方案 v3 第 7 节）：
- compose 轻量服务 preview-gateway，与 api 同镜像（python -m vega.preview_gateway），
  对外发布 18200-18299（默认，可由 VEGA_PREVIEW_PORT_START/END 调整）：每个活跃预览占一个端口 = 独立 origin；
- 每端口校验 HMAC 签名 token（绑定 user+thread+system+kind）→ 换 HttpOnly cookie 后跳转；
- 反代 HTTP（流式/gzip 透传）+ WebSocket（HMR）；HTML 响应强制 identity 并注入
  /__vega/annotate.js 与预览配置，剥离 CSP / X-Frame-Options 放行脚本与 iframe；
- 进程内每 2s 轮询 DB 中 running 的 fine_tune_preview，动态起停对应端口监听。

安全：端口只在内网；未授权返回 401/403；只代理已登记且 token_hash 匹配的运行中预览。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import posixpath
import time
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import urlsplit

import httpx
import uvicorn
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import RedirectResponse, Response, StreamingResponse
from sqlalchemy import select

from .config import get_settings
from .fine_tune import preview_token_hash, verify_preview_token
from .models import FineTunePreview, FineTuneThread, System
from .preview_runner import preview_auth_for
from .db import sessionmaker

log = logging.getLogger("vega.preview_gateway")

STATIC_DIR = Path(__file__).resolve().parent / "static"
COOKIE_NAME = "vega_preview"
TOKEN_QUERY = "__vega_token"
TOKEN_HEADER = "x-vega-preview-token"

_HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-length",
}
_STRIP_RESPONSE = {
    "content-security-policy",
    "content-security-policy-report-only",
    "x-frame-options",
    "content-length",
    "connection",
    "keep-alive",
    "transfer-encoding",
    "content-encoding",
    "set-cookie",  # 单独处理（透传/改写）
}


class PreviewTarget:
    def __init__(
        self,
        *,
        preview_id: int,
        thread_id: int,
        system_id: int,
        kind: str,
        internal_port: int,
        web_origin: str,
        token: str,
        runner_host: str | None = None,
        auth_headers: dict[str, str] | None = None,
        auth_cookies: dict[str, str] | None = None,
    ) -> None:
        self.preview_id = preview_id
        self.thread_id = thread_id
        self.system_id = system_id
        self.kind = kind
        self.internal_port = internal_port
        self.web_origin = web_origin
        self.token = token
        self.runner_host = runner_host or get_settings().preview_runner_host or "runner"
        # 系统 preview_config 配置的登录态（仅发往上游，不会注入页面或回给浏览器）
        self.auth_headers = dict(auth_headers or {})
        self.auth_cookies = dict(auth_cookies or {})

    @property
    def upstream_http(self) -> str:
        return f"http://{self.runner_host}:{self.internal_port}"

    @property
    def upstream_ws(self) -> str:
        return f"ws://{self.runner_host}:{self.internal_port}"


Resolver = Callable[[int, str], Awaitable[PreviewTarget | None]]


async def _db_resolve(public_port: int, token: str) -> PreviewTarget | None:
    payload = verify_preview_token(token)
    if not payload:
        return None
    async with sessionmaker()() as db:
        # 一次性带出系统 preview_config（登录态 headers/cookies），避免每请求多查一次系统表
        row = (
            await db.execute(
                select(FineTunePreview, System.preview_config)
                .join(System, System.id == FineTunePreview.system_id)
                .where(
                    FineTunePreview.public_port == public_port,
                    FineTunePreview.thread_id == int(payload["t"]),
                    FineTunePreview.system_id == int(payload["s"]),
                    FineTunePreview.kind == str(payload["k"]),
                    FineTunePreview.status == "running",
                )
            )
        ).first()
        if not row:
            return None
        preview, preview_config = row
        if not preview.internal_port:
            return None
        if not preview.token_hash or preview.token_hash != preview_token_hash(token):
            return None
        thread = await db.get(FineTuneThread, preview.thread_id)
        if not thread or thread.status != "active":
            return None
        try:
            auth_headers, auth_cookies = preview_auth_for(preview_config, preview.kind)
        except ValueError:
            log.warning("preview %s 的登录态配置非法，已忽略", preview.id)
            auth_headers, auth_cookies = {}, {}
        web_origin = str(payload.get("o") or "") or get_settings().preview_web_origin
        return PreviewTarget(
            preview_id=preview.id,
            thread_id=preview.thread_id,
            system_id=preview.system_id,
            kind=preview.kind,
            internal_port=int(preview.internal_port),
            web_origin=web_origin,
            token=token,
            auth_headers=auth_headers,
            auth_cookies=auth_cookies,
        )


def _strip_token_query(query: str) -> str:
    """只摘掉 token 参数，保留原始 query 编码与无值参数。

    不能 parse_qsl + urlencode 重组：Vite 的 SFC 样式请求形如
    `?vue&type=style&lang.css`，重编码会变成 `vue=&...&lang.css=`，破坏
    Vite 的 CSS 请求识别，返回 CSS 原文当 JS 执行导致白屏。
    """
    if not query:
        return ""
    kept: list[str] = []
    for part in query.split("&"):
        if not part:
            continue
        key = part.split("=", 1)[0]
        if key == TOKEN_QUERY:
            continue
        kept.append(part)
    return "&".join(kept)


def _injection_script(target: PreviewTarget) -> str:
    cfg = {
        "thread_id": target.thread_id,
        "system_id": target.system_id,
        "kind": target.kind,
        "web_origin": target.web_origin,
        "preview_id": target.preview_id,
    }
    # 防止 </script> 截断
    payload = json.dumps(cfg, ensure_ascii=False).replace("<", "\\u003c")
    return (
        '<script src="/__vega/html2canvas.min.js"></script>'
        f"<script>window.__VEGA_PREVIEW__ = {payload};</script>"
        '<script src="/__vega/annotate.js"></script>'
    )


def inject_annotate(html: str, target: PreviewTarget) -> str:
    """在 </body> 前注入标注脚本与配置；没有 body 直接追加。"""
    snippet = _injection_script(target)
    lower = html.lower()
    idx = lower.rfind("</body>")
    if idx >= 0:
        return html[:idx] + snippet + html[idx:]
    return html + snippet


def _is_document_request(path: str, headers) -> bool:
    accept = (headers.get("accept") or "").lower()
    if "text/html" in accept:
        return True
    ext = posixpath.splitext(path)[1].lower()
    if ext in (".html", ".htm") or ext == "":
        return True
    return False


def _strip_preview_cookie(raw: str) -> str:
    """去掉预览网关自己的 cookie，保留应用自己的 cookie。"""
    parts = [c.strip() for c in (raw or "").split(";") if c.strip()]
    kept = [c for c in parts if not c.startswith(f"{COOKIE_NAME}=")]
    return "; ".join(kept)


def _merge_cookies(browser_cookie: str, configured: dict[str, str]) -> str:
    """浏览器 Cookie 与配置 cookies 合并；同名以配置为准。"""
    merged: dict[str, str] = {}
    for part in (browser_cookie or "").split(";"):
        seg = part.strip()
        if "=" not in seg:
            continue
        name, val = seg.split("=", 1)
        if name.strip():
            merged[name.strip()] = val.strip()
    merged.update(configured)
    return "; ".join(f"{k}={v}" for k, v in merged.items())


def _apply_target_auth(headers: dict[str, str], target: PreviewTarget) -> dict[str, str]:
    """把 preview_config 配置的登录态合并进发往上游的请求头。

    配置 headers 不得覆盖 Host / X-Forwarded-* / hop-by-hop / 预览 token 头；
    cookies 与浏览器 Cookie 合并（同名以配置为准）。只在网关→上游方向生效。
    """
    out = dict(headers)
    for k, v in target.auth_headers.items():
        lk = k.lower()
        if lk in _HOP_BY_HOP or lk in ("host", "cookie", TOKEN_HEADER, TOKEN_QUERY):
            continue
        if lk.startswith("x-forwarded-"):
            continue
        for existing in [ek for ek in out if ek.lower() == lk]:
            out.pop(existing, None)
        out[k] = v
    if target.auth_cookies:
        browser_cookie = next((v for k, v in out.items() if k.lower() == "cookie"), "")
        for existing in [ek for ek in out if ek.lower() == "cookie"]:
            out.pop(existing, None)
        out["Cookie"] = _merge_cookies(browser_cookie, target.auth_cookies)
    return out


def _filter_request_headers(request_headers, *, identity: bool) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in request_headers.items():
        lk = k.lower()
        if lk in _HOP_BY_HOP or lk in ("host", TOKEN_HEADER, TOKEN_QUERY):
            continue
        if lk == "cookie":
            # 去掉预览网关自己的 cookie，保留应用自己的 cookie
            kept = _strip_preview_cookie(v)
            if not kept:
                continue
            out[k] = kept
            continue
        if lk == "accept-encoding":
            if identity:
                out["Accept-Encoding"] = "identity"
            else:
                out[k] = v
            continue
        out[k] = v
    if identity:
        out["Accept-Encoding"] = "identity"
    return out


def _filter_response_headers(resp_headers, *, public_origin: str, target: PreviewTarget) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for k, v in resp_headers.raw:
        lk = k.decode("latin-1").lower() if isinstance(k, bytes) else k.lower()
        val = v.decode("latin-1") if isinstance(v, bytes) else v
        if lk in _STRIP_RESPONSE or lk in _HOP_BY_HOP:
            continue
        if lk == "location":
            # 上游绝对跳转改写回预览公开 origin
            up = target.upstream_http
            if val.startswith(up):
                val = public_origin + val[len(up):]
        if lk == "set-cookie":
            # 去掉 Domain 约束，让 cookie 落在预览独立 origin 上
            segs = [s.strip() for s in val.split(";") if s.strip()]
            segs = [s for s in segs if not s.lower().startswith("domain=")]
            val = "; ".join(segs)
        out.append((lk, val))
    return out


def _make_app(
    public_port: int,
    *,
    resolve: Resolver,
    static_dir: Path | None = None,
    upstream_override: Callable[[PreviewTarget], str] | None = None,
) -> FastAPI:
    app = FastAPI(title=f"vega-preview-gateway:{public_port}")
    static_root = static_dir or STATIC_DIR
    last_touch: dict[int, float] = {}

    async def _touch_activity(preview_id: int) -> None:
        """空闲计时：预览有 HTTP/WS 活动就续 last_active_at（60s 节流，避免每个静态资源都写库）。"""
        now = time.monotonic()
        if now - last_touch.get(preview_id, 0.0) < 60.0:
            return
        last_touch[preview_id] = now
        try:
            from sqlalchemy import update

            from .models import FineTunePreview, utcnow

            async with sessionmaker()() as db:
                await db.execute(
                    update(FineTunePreview)
                    .where(FineTunePreview.id == preview_id)
                    .values(last_active_at=utcnow())
                )
                await db.commit()
        except Exception:  # noqa: BLE001 续期失败不影响代理
            log.debug("touch preview activity failed", exc_info=True)

    async def _resolve_from_request(request: Request) -> tuple[PreviewTarget | None, str]:
        """返回 (target, token)；兼容 query token 与 cookie / header。"""
        token = request.query_params.get(TOKEN_QUERY) or ""
        if token:
            return await resolve(public_port, token), token
        token = request.headers.get(TOKEN_HEADER) or ""
        if token:
            return await resolve(public_port, token), token
        token = request.cookies.get(COOKIE_NAME) or ""
        if token:
            return await resolve(public_port, token), token
        return None, ""

    async def _authenticate(request: Request) -> tuple[PreviewTarget | None, Response | None]:
        token = ""
        from_query = False
        qtoken = request.query_params.get(TOKEN_QUERY)
        if qtoken:
            token = qtoken
            from_query = True
        elif request.headers.get(TOKEN_HEADER):
            token = request.headers.get(TOKEN_HEADER) or ""
        elif request.cookies.get(COOKIE_NAME):
            token = request.cookies.get(COOKIE_NAME) or ""
        if not token:
            return None, Response(
                "<html><body><h3>401 未授权：缺少预览 token</h3></body></html>",
                status_code=401,
                media_type="text/html",
            )
        target = await resolve(public_port, token)
        if not target:
            return None, Response(
                "<html><body><h3>403 预览 token 无效、已过期或预览已停止</h3></body></html>",
                status_code=403,
                media_type="text/html",
            )
        if from_query:
            # 换 HttpOnly cookie 后跳转到干净 URL（去掉 token）
            qs = _strip_token_query(str(request.url.query or ""))
            loc = request.url.path + (f"?{qs}" if qs else "")
            resp = RedirectResponse(loc, status_code=302)
            ttl = get_settings().preview_token_ttl_s
            resp.set_cookie(
                COOKIE_NAME,
                token,
                max_age=ttl,
                httponly=True,
                samesite="lax",
                path="/",
            )
            return None, resp
        return target, None

    @app.get("/__vega/annotate.js")
    async def annotate_js() -> Response:
        p = static_root / "annotate.js"
        return Response(
            p.read_text(encoding="utf-8") if p.exists() else "",
            media_type="application/javascript",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/__vega/html2canvas.min.js")
    async def html2canvas_js() -> Response:
        p = static_root / "html2canvas.min.js"
        return Response(
            p.read_bytes() if p.exists() else b"",
            media_type="application/javascript",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    @app.api_route(
        "/{full_path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    )
    async def proxy_http(full_path: str, request: Request):
        target, resp = await _authenticate(request)
        if resp is not None:
            return resp
        assert target is not None
        await _touch_activity(target.preview_id)
        upstream_base = (
            upstream_override(target) if upstream_override else target.upstream_http
        ).rstrip("/")
        qs = _strip_token_query(str(request.url.query or ""))
        path = "/" + full_path if full_path else "/"
        url = upstream_base + path + (f"?{qs}" if qs else "")
        is_doc = _is_document_request(path, request.headers)
        headers = _filter_request_headers(request.headers, identity=True)
        # 合并系统 preview_config 配置的登录态（headers / cookies）
        headers = _apply_target_auth(headers, target)
        # 上游 devserver（Vite/Next 等）按 localhost 处理 Host 检查；公开 Host 放 X-Forwarded-Host
        headers["Host"] = f"localhost:{target.internal_port}"
        if request.headers.get("host"):
            headers["X-Forwarded-Host"] = request.headers["host"]
        headers["X-Forwarded-Proto"] = "http"
        body = await request.body()
        public_origin = f"{request.url.scheme}://{request.url.netloc}"
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0),
            follow_redirects=False,
        )
        try:
            req = client.build_request(
                request.method, url, headers=headers, content=body if body else None
            )
            up = await client.send(req, stream=True)
        except httpx.HTTPError as e:
            await client.aclose()
            return Response(
                f"<html><body><h3>502 预览服务不可达</h3><pre>{type(e).__name__}: {e}</pre></body></html>",
                status_code=502,
                media_type="text/html",
            )
        ctype = (up.headers.get("content-type") or "").lower()
        # HTML 文档：完整读取 → 注入标注脚本（强制 identity 避免 gzip 解不开）
        if "text/html" in ctype and request.method != "HEAD":
            try:
                raw = await up.aread()
            finally:
                await up.aclose()
                await client.aclose()
            if "gzip" in (up.headers.get("content-encoding") or "").lower() and raw[:2] == b"\x1f\x8b":
                import gzip

                raw = gzip.decompress(raw)
            text = raw.decode(up.encoding or "utf-8", errors="replace")
            text = inject_annotate(text, target)
            out_headers = dict(_filter_response_headers(up.headers, public_origin=public_origin, target=target))
            out_headers["content-type"] = up.headers.get("content-type") or "text/html; charset=utf-8"
            out_headers["content-length"] = str(len(text.encode("utf-8")))
            out_headers["cache-control"] = "no-store"
            return Response(text.encode("utf-8"), status_code=up.status_code, headers=out_headers)

        async def body_iter():
            try:
                async for chunk in up.aiter_raw():
                    if chunk:
                        yield chunk
            finally:
                await up.aclose()
                await client.aclose()

        out_headers = _filter_response_headers(up.headers, public_origin=public_origin, target=target)
        # 透传 gzip 时保留 content-encoding(原始 raw 是压缩后的)
        if up.headers.get("content-encoding"):
            out_headers.append(("content-encoding", up.headers["content-encoding"]))
        return StreamingResponse(
            body_iter(),
            status_code=up.status_code,
            headers=dict(out_headers),
            media_type=up.headers.get("content-type"),
        )

    @app.websocket("/{full_path:path}")
    async def proxy_ws(websocket: WebSocket, full_path: str):
        token = (
            websocket.query_params.get(TOKEN_QUERY)
            or websocket.cookies.get(COOKIE_NAME)
            or (websocket.headers.get(TOKEN_HEADER) or "")
        )
        target = await resolve(public_port, token) if token else None
        if not target:
            await websocket.close(code=4403)
            return
        await _touch_activity(target.preview_id)
        upstream_base = (
            upstream_override(target) if upstream_override else target.upstream_ws
        ).rstrip("/")
        qs = _strip_token_query(str(websocket.url.query or ""))
        url = upstream_base + "/" + full_path + (f"?{qs}" if qs else "")
        subs = [
            x.strip()
            for x in (websocket.headers.get("sec-websocket-protocol") or "").split(",")
            if x.strip()
        ]
        origin_hdr = websocket.headers.get("origin")
        fwd_host = websocket.headers.get("host") or ""
        # 合并系统 preview_config 配置的登录态；无配置时保持原行为（只带 X-Forwarded-Host）
        ws_headers: dict[str, str] = {}
        cfg_origin: str | None = None
        if target.auth_headers or target.auth_cookies:
            browser_cookie = _strip_preview_cookie(websocket.headers.get("cookie") or "")
            base = {"Cookie": browser_cookie} if browser_cookie else {}
            for k, v in _apply_target_auth(base, target).items():
                lk = k.lower()
                if lk == "origin":
                    cfg_origin = v
                    continue
                if lk in ("host", "x-forwarded-host", "x-forwarded-proto", "x-forwarded-for"):
                    continue
                if lk.startswith("sec-websocket-"):
                    continue
                ws_headers[k] = v
        if fwd_host:
            ws_headers["X-Forwarded-Host"] = fwd_host
        eff_origin = cfg_origin if cfg_origin is not None else origin_hdr
        try:
            import websockets

            try:
                conn = websockets.connect(
                    url,
                    subprotocols=subs or None,
                    origin=eff_origin,
                    additional_headers=ws_headers or None,
                )
            except TypeError:  # 旧版 websockets 用 extra_headers，且不接受 origin kwarg
                legacy_headers = dict(ws_headers)
                if eff_origin:
                    legacy_headers["Origin"] = eff_origin
                conn = websockets.connect(
                    url,
                    subprotocols=subs or None,
                    extra_headers=legacy_headers or None,
                )
        except Exception as e:  # noqa: BLE001
            log.warning("websocket proxy connect error: %s", e, exc_info=True)
            await websocket.close(code=1011)
            return
        try:
            async with conn as upstream:
                await websocket.accept(subprotocol=getattr(upstream, "subprotocol", None))

                async def c2u():
                    try:
                        while True:
                            msg = await websocket.receive()
                            if msg.get("type") == "websocket.disconnect":
                                return
                            if msg.get("text") is not None:
                                await upstream.send(msg["text"])
                            elif msg.get("bytes") is not None:
                                await upstream.send(msg["bytes"])
                    except (WebSocketDisconnect, RuntimeError, Exception):
                        return

                async def u2c():
                    try:
                        async for data in upstream:
                            if isinstance(data, bytes):
                                await websocket.send_bytes(data)
                            else:
                                await websocket.send_text(data)
                    except Exception:
                        return

                t1 = asyncio.create_task(c2u())
                t2 = asyncio.create_task(u2c())
                _done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
                for t in pending:
                    t.cancel()
                with contextlib.suppress(Exception):
                    await asyncio.gather(*pending, return_exceptions=True)
        except Exception as e:  # noqa: BLE001
            log.debug("websocket proxy ended: %s", e)
            with contextlib.suppress(Exception):
                await websocket.close(code=1011)

    return app


def create_gateway_app(
    public_port: int,
    *,
    resolve: Resolver | None = None,
    static_dir: Path | None = None,
    upstream_override: Callable[[PreviewTarget], str] | None = None,
) -> FastAPI:
    """构造某个公开端口的网关 ASGI app（测试可直接注入 resolve / upstream_override）。"""
    return _make_app(
        public_port,
        resolve=resolve or _db_resolve,
        static_dir=static_dir,
        upstream_override=upstream_override,
    )


class PreviewGatewayManager:
    """轮询 DB 中 running 的预览，按 public_port 动态起停 uvicorn 监听。"""

    def __init__(self, *, poll_s: float | None = None, host: str = "0.0.0.0") -> None:
        self.poll_s = poll_s or get_settings().preview_gateway_poll_s
        self.host = host
        self._servers: dict[int, uvicorn.Server] = {}
        self._tasks: dict[int, asyncio.Task] = {}

    async def active_ports(self) -> dict[int, int]:
        async with sessionmaker()() as db:
            rows = (
                await db.scalars(
                    select(FineTunePreview).where(
                        FineTunePreview.status == "running",
                        FineTunePreview.internal_port.is_not(None),
                    )
                )
            ).all()
            return {p.public_port: int(p.internal_port) for p in rows}

    async def _start_port(self, port: int) -> None:
        if port in self._servers:
            return
        app = create_gateway_app(port)
        config = uvicorn.Config(
            app,
            host=self.host,
            port=port,
            log_level="warning",
            lifespan="off",
            timeout_graceful_shutdown=1,
            ws="websockets",
        )
        server = uvicorn.Server(config)
        server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        self._servers[port] = server
        self._tasks[port] = asyncio.create_task(server.serve())
        log.info("preview gateway listening on :%s", port)

    async def _stop_port(self, port: int) -> None:
        server = self._servers.pop(port, None)
        task = self._tasks.pop(port, None)
        if server is not None:
            server.should_exit = True
        if task is not None:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                try:
                    await asyncio.wait_for(asyncio.shield(task), timeout=2)
                except asyncio.TimeoutError:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task
        log.info("preview gateway stopped :%s", port)

    async def sync_once(self) -> None:
        try:
            active = await self.active_ports()
        except Exception:  # noqa: BLE001 DB 暂不可用不崩，下轮重试
            log.warning("preview gateway poll DB failed", exc_info=True)
            return
        wanted = set(active)
        for port in list(self._servers):
            if port not in wanted:
                await self._stop_port(port)
        for port in wanted:
            if port not in self._servers:
                try:
                    await self._start_port(port)
                except Exception:  # noqa: BLE001
                    log.warning("start preview listener :%s failed", port, exc_info=True)

    async def stop_all(self) -> None:
        for port in list(self._servers):
            await self._stop_port(port)

    async def run(self) -> None:
        log.info(
            "preview gateway manager started (ports %s-%s, poll=%ss)",
            get_settings().preview_port_start,
            get_settings().preview_port_end,
            self.poll_s,
        )
        try:
            while True:
                await self.sync_once()
                await asyncio.sleep(self.poll_s)
        finally:
            await self.stop_all()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(PreviewGatewayManager().run())


if __name__ == "__main__":
    main()
