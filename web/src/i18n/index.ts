import i18n from "i18next";
import { initReactI18next } from "react-i18next";
import dayjs from "dayjs";
import "dayjs/locale/zh-cn";
import type { DeepKeys } from "./types";
import type { zh } from "./locales/zh";

export type Lang = "zh" | "en";
/** 类型只从 zh 引入：运行时两份语言包按需动态 import，编译期结构护栏仍在 locales/en.ts。 */
export type MsgKey = DeepKeys<typeof zh>;

/** 与 group.tsx 同款持久化：存过就用存的，否则跟随浏览器（非中文浏览器给英文）。 */
const KEY = "vega_lang";

type Pack = Record<string, unknown>;

// 两份语言包各自成动态 chunk：启动只拉当前语言，切换时再拉另一份并缓存。
const loaders: Record<Lang, () => Promise<Pack>> = {
  zh: () => import("./locales/zh").then((m) => m.zh as unknown as Pack),
  en: () => import("./locales/en").then((m) => m.en as unknown as Pack),
};

function detectLang(): Lang {
  const stored = localStorage.getItem(KEY);
  if (stored === "zh" || stored === "en") return stored;
  return (navigator.language || "").toLowerCase().startsWith("zh") ? "zh" : "en";
}

/** 一处设置语言相关的全局副作用：dayjs、<html lang>、标题。 */
function apply(lng: string) {
  const lang: Lang = lng.toLowerCase().startsWith("en") ? "en" : "zh";
  dayjs.locale(lang === "zh" ? "zh-cn" : "en");
  document.documentElement.lang = lang === "zh" ? "zh-CN" : "en";
  document.title = i18n.t("app.title");
}

i18n.on("languageChanged", apply);

let initPromise: Promise<typeof i18n> | null = null;

/** 启动一次：只加载初始语言包，完成后再挂载 React（main.tsx 等待此 Promise）。 */
export function initI18n(): Promise<typeof i18n> {
  if (!initPromise) {
    initPromise = (async () => {
      const initial = detectLang();
      const pack = await loaders[initial]();
      await i18n.use(initReactI18next).init({
        resources: { [initial]: { translation: pack } },
        lng: initial,
        fallbackLng: "zh",
        supportedLngs: ["zh", "en"],
        initAsync: false,
        interpolation: { escapeValue: false },
        debug: import.meta.env.DEV,
        returnNull: false,
      });
      apply(initial);
      return i18n;
    })();
  }
  return initPromise;
}

let setSeq = 0;

export const setLang = async (lng: Lang): Promise<void> => {
  localStorage.setItem(KEY, lng);
  const seq = ++setSeq;
  if (!i18n.hasResourceBundle(lng, "translation")) {
    const pack = await loaders[lng]();
    if (seq !== setSeq) return;
    i18n.addResourceBundle(lng, "translation", pack, true, true);
  }
  if (seq === setSeq) await i18n.changeLanguage(lng);
};

export const getLang = (): Lang => (i18n.resolvedLanguage === "en" ? "en" : "zh");

export default i18n;
