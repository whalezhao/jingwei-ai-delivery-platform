/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** 对外可达的 vega API 基地址（节点启动命令展示用）；留空取当前页面同源。 */
  readonly VITE_API_BASE_URL?: string;
}

interface Window {
  /** 构建时注入：为 true 时使用 HashRouter（静态托管/预览），否则 BrowserRouter。 */
  VEGA_HASH_ROUTER?: boolean;
}
