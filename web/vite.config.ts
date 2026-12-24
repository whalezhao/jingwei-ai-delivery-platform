import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

/** 取 node_modules 下包名（兼容 pnpm 的 .pnpm/<pkg>@ver/node_modules/<pkg> 嵌套）。 */
function packageName(id: string): string | null {
  const marker = "node_modules/";
  const idx = id.lastIndexOf(marker);
  if (idx < 0) return null;
  const rest = id.slice(idx + marker.length);
  const segs = rest.split("/");
  return rest.startsWith("@") ? segs.slice(0, 2).join("/") : segs[0];
}

const REACT_PKGS = new Set([
  "react",
  "react-dom",
  "react-router",
  "react-router-dom",
  "scheduler",
]);
const MOTION_PKGS = new Set([
  "motion",
  "framer-motion",
  "motion-dom",
  "motion-utils",
]);
const I18N_PKGS = new Set([
  "i18next",
  "react-i18next",
  "dayjs",
  "html-parse-stringify",
  "void-elements",
]);
const MARKDOWN_PKGS = new Set([
  "react-markdown",
  "remark-gfm",
  "remark-parse",
  "remark-rehype",
  "unified",
  "bail",
  "trough",
  "is-plain-obj",
  "vfile",
  "devlop",
  "ccount",
  "character-entities",
  "character-entities-legacy",
  "character-entities-html4",
  "character-reference-invalid",
  "decode-named-character-reference",
  "escape-string-regexp",
  "longest-streak",
  "markdown-table",
  "parse-entities",
  "space-separated-tokens",
  "comma-separated-tokens",
  "stringify-entities",
  "trim-lines",
  "zwitch",
  "property-information",
  "style-to-object",
  "style-to-js",
  "inline-style-parser",
  "html-url-attributes",
  "estree-util-is-identifier-name",
  "estree-util-visit",
  "unist-util-position",
  "unist-util-stringify-position",
  "unist-util-visit",
  "unist-util-visit-parents",
  "hast-util-to-jsx-runtime",
  "hast-util-whitespace",
  "hast-util-from-parse5",
  "hast-util-parse-selector",
  "hastscript",
  "web-namespaces",
]);
const MARKDOWN_PREFIXES = ["micromark", "mdast-", "hast-", "unist-", "remark-", "rehype-", "estree-", "vfile-"];

// 本地 dev 代理目标：默认连本地 Docker 部署；设 VEGA_DEV_PROXY_TARGET 可指向远程服务（如 http://192.168.254.246:8180）
const DEV_PROXY_TARGET =
  (globalThis as { process?: { env?: Record<string, string | undefined> } }).process?.env?.VEGA_DEV_PROXY_TARGET ||
  "http://127.0.0.1:8180";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: { "@": new URL("./src", import.meta.url).pathname },
  },
  build: {
    rollupOptions: {
      output: {
        // 把首屏公共依赖拆成独立长缓存 vendor chunk，页面 chunk 只留业务代码
        manualChunks(id) {
          const pkg = packageName(id);
          if (!pkg) return;
          if (REACT_PKGS.has(pkg)) return "vendor-react";
          if (MOTION_PKGS.has(pkg)) return "vendor-motion";
          if (I18N_PKGS.has(pkg)) return "vendor-i18n";
          if (pkg === "lucide-react") return "vendor-icons";
          if (pkg.startsWith("@floating-ui/")) return "vendor-floating";
          if (
            MARKDOWN_PKGS.has(pkg) ||
            MARKDOWN_PREFIXES.some((p) => pkg.startsWith(p))
          )
            return "vendor-markdown";
          return;
        },
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      // Agent-Memory 面板：与 prod nginx 的 /am/ 反代保持一致，同源才能免登
      "/api/v1": { target: DEV_PROXY_TARGET, changeOrigin: true },
      "/am": { target: DEV_PROXY_TARGET, changeOrigin: true },
      "/assets": { target: DEV_PROXY_TARGET, changeOrigin: true },
      "/logo.png": { target: DEV_PROXY_TARGET, changeOrigin: true },
      // 容器里的 Vega API（web nginx 反代），与 8180 共用同一个 PG
      "/api": { target: DEV_PROXY_TARGET, changeOrigin: true },
      "/webhooks": { target: DEV_PROXY_TARGET, changeOrigin: true },
    },
  },
});
