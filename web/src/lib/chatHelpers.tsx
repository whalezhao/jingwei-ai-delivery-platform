import type { Dispatch, ReactNode, SetStateAction } from "react";
import {
  Bot,
  Check,
  CircleHelp,
  Code2,
  FileSearch,
  FileText,
  Globe,
  Pencil,
  PenLine,
  Search,
  Wrench,
} from "lucide-react";
import { token } from "../api";
import i18n, { type MsgKey } from "../i18n";

/**
 * 需求对话（RequirementChat）与任务详情（TaskDetail）共用的纯节点 / 流式辅助。
 * 抽到独立模块后，TaskDetail 不再连带加载整个聊天页 chunk 与 markdown vendor。
 */

const STALE_MS = 40_000;

/** SSE：fetch 流式读 /plan/stream（EventSource 带不了 Authorization 头）。 */
export async function openStream(
  reqId: number,
  signal: AbortSignal,
  on: (evt: any) => void,
  mode?: "requirement" | "plan",
): Promise<void> {
  const q = mode ? `?mode=${mode}` : "";
  const r = await fetch(`/api/requirements/${reqId}/plan/stream${q}`, {
    headers: { Authorization: `Bearer ${token.get()}` },
    signal,
  });
  if (!r.ok || !r.body) throw new Error(`stream ${r.status}`);
  const reader = r.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  try {
    while (!signal.aborted) {
      const readP = reader.read();
      readP.catch(() => {}); // 输给看门狗后被 cancel 的 read，别变成 unhandled rejection
      let timer: number | undefined;
      let res: ReadableStreamReadResult<Uint8Array>;
      try {
        res = await Promise.race([
          readP,
          new Promise<never>((_, rej) => {
            timer = window.setTimeout(() => rej(new Error("stale")), STALE_MS);
          }),
        ]);
      } finally {
        clearTimeout(timer);
      }
      const { done, value } = res;
      if (done) return;
      buf += dec.decode(value, { stream: true });
      let i: number;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const block = buf.slice(0, i);
        buf = buf.slice(i + 2);
        for (const line of block.split("\n")) {
          if (line.startsWith("data: ")) {
            try {
              on(JSON.parse(line.slice(6)));
            } catch {
              /* 跳过坏帧 */
            }
          }
        }
      }
    }
  } finally {
    reader.cancel().catch(() => {});
  }
}

/** 工具 → 类型图标 + 人话标签 + 关键入参字段（动作行展示用） */
const TOOL_META: Record<string, { icon: ReactNode; label: MsgKey; arg?: string }> = {
  Bash: { icon: <Code2 size={14} />, label: "reqChat.tool.bash", arg: "command" },
  Write: { icon: <PenLine size={14} />, label: "reqChat.tool.write", arg: "file_path" },
  Edit: { icon: <Pencil size={14} />, label: "reqChat.tool.edit", arg: "file_path" },
  Read: { icon: <FileText size={14} />, label: "reqChat.tool.read", arg: "file_path" },
  Grep: { icon: <Search size={14} />, label: "reqChat.tool.grep", arg: "pattern" },
  Glob: { icon: <FileSearch size={14} />, label: "reqChat.tool.glob", arg: "pattern" },
  Task: { icon: <Bot size={14} />, label: "reqChat.tool.task", arg: "description" },
  WebFetch: { icon: <Globe size={14} />, label: "reqChat.tool.webFetch", arg: "url" },
  WebSearch: { icon: <Globe size={14} />, label: "reqChat.tool.webSearch", arg: "query" },
  AskUserQuestion: { icon: <CircleHelp size={14} />, label: "reqChat.tool.ask", arg: "question" },
  ExitPlanMode: { icon: <Check size={14} />, label: "reqChat.tool.exitPlan", arg: "plan" },
};

export function toolMeta(name?: string) {
  const m = TOOL_META[name || ""];
  return m
    ? { icon: m.icon, label: i18n.t(m.label), arg: m.arg }
    : {
        icon: <Wrench size={14} />,
        label: name || i18n.t("reqChat.tool.fallback"),
        arg: undefined,
      };
}

/** 从工具入参 JSON 里挑人话字段（命令/文件路径/描述…），截断 JSON 退回首行 */
export function toolArg(name: string | undefined, input: string): string {
  try {
    const obj = JSON.parse(input || "{}");
    // AskUserQuestion 的 questions 是「JSON 字符串套数组」，取首个问题的正文
    if (name === "AskUserQuestion") {
      const q = typeof obj.questions === "string" ? JSON.parse(obj.questions) : obj.questions;
      const first = Array.isArray(q) ? q[0]?.question : "";
      if (typeof first === "string" && first) return first;
    }
    const arg = TOOL_META[name || ""]?.arg;
    if (arg) {
      const v = obj[arg];
      if (typeof v === "string" && v) return v;
    }
  } catch {
    /* 截断过的坏 JSON */
  }
  return (input || "").split("\n")[0];
}

/** 官方 demo 同款动作行：灰底圆角 + 类型图标 + 等宽参数 */
export function actionRow(icon: ReactNode, text: string, tone?: "ok" | "err", label?: string) {
  return (
    <div className={`tc-action${tone ? ` ${tone}` : ""}`}>
      <span className="tc-action-ico">{icon}</span>
      {label && <span className="tc-action-label">{label}</span>}
      <code>{text}</code>
    </div>
  );
}

/** 思考正文块：左侧细竖线（官方 demo「深度思考」样式） */
export function thinkBlock(text: string) {
  return <div className="tc-think-block">{text}</div>;
}

/** 思考链展开态：活跃末节点自动展开，用户点过的节点以手动选择为准。
 *  state（manual）必须挂在组件顶部无条件调用；expandedKeys 渲染期纯计算，
 *  避免在渲染路径里 setState（ThoughtChain 受控模式会告警）。 */
export function chainExpandedKeys(manual: Record<string, boolean>, lastKey?: string): string[] {
  const keys = Object.entries(manual)
    .filter(([, v]) => v)
    .map(([k]) => k);
  if (lastKey && manual[lastKey] === undefined) keys.push(lastKey);
  return keys;
}

export function chainExpandSetter(
  setManual: Dispatch<SetStateAction<Record<string, boolean>>>,
  prevKeys: string[],
) {
  return (keys: string[]) =>
    // ThoughtChain 在自家 state updater 里回调 onExpand，同步写父组件 state 会触发
    // 「渲染过程中更新其他组件」告警；丢到微任务里等本次渲染结束再写
    queueMicrotask(() =>
      setManual((m) => {
        const next = { ...m };
        keys.filter((k) => !prevKeys.includes(k)).forEach((k) => (next[k] = true));
        prevKeys.filter((k) => !keys.includes(k)).forEach((k) => (next[k] = false));
        return next;
      }),
    );
}
