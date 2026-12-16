"""浏览器出口代理。

代理地址属于部署信息（哪台机器上的哪个 VPN 口），客户既不知道也不该配；
部署时用 BROWSER_PROXY_ROUTES 按目标主机声明，或用 BROWSER_PROXY_OPTIONS
给出一组可选的出口，环境里只存 ``vpn:<code>``。
"""

import fnmatch
from urllib.parse import urlparse

from .config import get_settings


def parse_routes(raw: str) -> list[tuple[str, str]]:
    routes: list[tuple[str, str]] = []
    for item in raw.split(","):
        pattern, _, proxy = item.partition("=")
        pattern, proxy = pattern.strip(), proxy.strip()
        if pattern and proxy:
            routes.append((pattern, proxy))
    return routes


def parse_options(raw: str) -> list[tuple[str, str, str]]:
    """解析 code:名称:代理地址。名称里不能有冒号，地址里的冒号不受影响。"""
    options: list[tuple[str, str, str]] = []
    for item in raw.split(","):
        code, _, rest = item.partition(":")
        name, _, proxy = rest.partition(":")
        code, name, proxy = code.strip(), name.strip(), proxy.strip()
        if code and name and proxy:
            options.append((code, name, proxy))
    return options


def list_proxy_options(raw: str | None = None) -> list[dict[str, str]]:
    """给界面用的出口列表；只出名称，不出地址。"""
    if raw is None:
        raw = get_settings().browser_proxy_options
    return [{"code": code, "name": name} for code, name, _ in parse_options(raw)]


def resolve_browser_proxy(
    url: str | None,
    override: str | None = None,
    *,
    routes: str | None = None,
    options: str | None = None,
) -> str | None:
    """按被测地址的主机找对应出口；环境上选的出口优先。"""
    if override:
        if override.startswith("vpn:"):
            code = override[4:]
            raw = get_settings().browser_proxy_options if options is None else options
            for option_code, _, proxy in parse_options(raw):
                if option_code == code:
                    return proxy
            return None
        return override
    host = urlparse(url or "").hostname
    if not host:
        return None
    raw = get_settings().browser_proxy_routes if routes is None else routes
    for pattern, proxy in parse_routes(raw):
        if fnmatch.fnmatch(host, pattern):
            return proxy
    return None