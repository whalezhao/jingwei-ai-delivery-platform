import { createRoot } from "react-dom/client";
import "@fontsource-variable/geist";
import "@fontsource-variable/geist-mono";
import { initI18n } from "./i18n";
import "./styles/theme.css";
import "./global.css";
import App from "./App";

// 语言包按语言动态 import：初始化完成后再挂载 React，首屏不会打进另一份语言包。
void initI18n().then(() => {
  createRoot(document.getElementById("root")!).render(<App />);
});
