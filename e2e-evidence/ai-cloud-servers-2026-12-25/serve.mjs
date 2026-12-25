// 托管 web/dist（SPA 回退），并把 /api 代理到真实 vega-api。
// 用法：node serve.mjs <distDir> <port> <apiBase>
import http from "node:http";
import { readFileSync, existsSync } from "node:fs";
import { extname, join } from "node:path";

const root = process.argv[2];
const port = Number(process.argv[3] || 4182);
const apiBase = process.argv[4] || "http://127.0.0.1:8199";
const types = {
  ".html": "text/html",
  ".js": "application/javascript",
  ".css": "text/css",
  ".json": "application/json",
  ".png": "image/png",
  ".svg": "image/svg+xml",
  ".woff2": "font/woff2",
};

http
  .createServer(async (req, res) => {
    const url = new URL(req.url, "http://x");
    if (url.pathname.startsWith("/api") || url.pathname.startsWith("/webhooks") || url.pathname.startsWith("/am")) {
      const chunks = [];
      for await (const c of req) chunks.push(c);
      try {
        const up = await fetch(apiBase + req.url, {
          method: req.method,
          headers: { ...req.headers, host: undefined },
          body: ["GET", "HEAD"].includes(req.method) ? undefined : Buffer.concat(chunks),
        });
        const body = Buffer.from(await up.arrayBuffer());
        res.writeHead(up.status, {
          "content-type": up.headers.get("content-type") || "application/json",
        });
        res.end(body);
      } catch (e) {
        res.writeHead(502, { "content-type": "application/json" });
        res.end(JSON.stringify({ detail: `proxy error: ${e}` }));
      }
      return;
    }
    const p = decodeURIComponent(url.pathname);
    let f = join(root, p);
    if (!existsSync(f) || !extname(f)) f = join(root, "index.html");
    try {
      res.writeHead(200, { "content-type": types[extname(f)] || "application/octet-stream" });
      res.end(readFileSync(f));
    } catch {
      res.writeHead(404);
      res.end();
    }
  })
  .listen(port, "127.0.0.1");
