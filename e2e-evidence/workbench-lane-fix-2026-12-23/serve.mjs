import http from "node:http";
import { readFileSync, existsSync } from "node:fs";
import { extname, join } from "node:path";

const root = process.argv[2];
const port = Number(process.argv[3] || 4181);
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
  .createServer((req, res) => {
    const p = decodeURIComponent(new URL(req.url, "http://x").pathname);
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
