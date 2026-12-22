"""本地 mock GitLab（API v4）：给分支下拉接口返回分支 + tag。

监听 127.0.0.1:8199，仅实现本证据用到的 3 个 GET：
  /api/v4/projects/1001/repository/branches
  /api/v4/projects/1001/repository/tags
  /api/v4/projects/1001/environments
"""

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse

BRANCHES = ["master", "develop", "release/2026", "feature/ai-base"]
# develop 同时是分支名：接口应按分支优先去重，不出现在 tags 里
TAGS = ["develop", "v1.0.0", "v2.3.1", "baseline-2026-12"]
ENVIRONMENTS = [{"name": "staging"}, {"name": "prod"}]


class Handler(BaseHTTPRequestHandler):
    def _json(self, code: int, payload) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        page = 1
        for part in url.query.split("&"):
            if part.startswith("page="):
                page = int(part.split("=", 1)[1] or 1)
        print(f"GET {self.path} token={self.headers.get('PRIVATE-TOKEN')}", flush=True)
        if url.path == "/api/v4/projects/1001/repository/branches":
            rows = [{"name": b} for b in BRANCHES] if page == 1 else []
            return self._json(200, rows)
        if url.path == "/api/v4/projects/1001/repository/tags":
            rows = [{"name": t} for t in TAGS] if page == 1 else []
            return self._json(200, rows)
        if url.path == "/api/v4/projects/1001/environments":
            return self._json(200, ENVIRONMENTS)
        return self._json(404, {"message": "404 Not Found"})

    def log_message(self, format, *args) -> None:  # 静默默认 stderr 日志
        return


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", 8199), Handler).serve_forever()
