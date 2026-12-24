/** 用例 YAML 步骤预览/单步选项的纯函数与常量（从原 QaFeature AI 弹窗中抽出，供 CaseDraft 页面复用）。 */
import i18n, { type MsgKey } from "../../i18n";

/** 新建用例的默认 YAML：走 i18n，中英文各自给示例文案。 */
export const defaultYaml = (): string => i18n.t("qa.case.defaultYaml");

export type Step = { case: string; case_index: number; index: number; kind: string; text: string };

/** 步骤按 case 分组：一份 YAML 里可以有多个 case，编号要在各自 case 内数。 */

/** 步骤与 YAML 行一一对应的着色：同一条 case 用同一个色，方便左右对照 */
export const STEP_TONES = [
  { cell: "bg-sky-50", line: "#7dd3fc" },
  { cell: "bg-violet-50", line: "#c4b5fd" },
  { cell: "bg-amber-50", line: "#fbbf24" },
  { cell: "bg-emerald-50", line: "#6ee7b7" },
  { cell: "bg-rose-50", line: "#fda4af" },
  { cell: "bg-cyan-50", line: "#67e8f9" },
  { cell: "bg-orange-50", line: "#fdba74" },
  { cell: "bg-lime-50", line: "#bef264" },
];

export type YamlRow = {
  step?: Step;
  tone?: number;
  /** 这条 case 的下标：左侧用来画「一条 case 一个气泡」 */
  caseIndex?: number;
  /** 这一块里有 `- name:` 时，左侧显示同一条 case 名，左右才对得上 */
  caseName?: string;
  lines: { no: number; text: string }[];
};

/**
 * 把 YAML 按步骤切开，供左右两栏并排对照。
 * 不引 YAML 库：步骤清单已经由后端按 `- kind:` 的顺序给出，这里只按同一顺序找起始行，
 * 行数对不上（用户正在手改、格式不规范）就退回整块展示，不做猜测。
 */
export function yamlRows(yaml: string, steps: Step[]): YamlRow[] {
  const lines = yaml.replace(/\n+$/, "").split("\n");
  const caseStarts: number[] = [];
  lines.forEach((line, i) => {
    if (/^\s*-\s+name\s*:/.test(line)) caseStarts.push(i);
  });
  const starts: number[] = [];
  let cur = 0;
  for (const s of steps) {
    const re = new RegExp(`^\\s*-\\s+${s.kind}\\s*:`);
    while (cur < lines.length && !re.test(lines[cur])) cur++;
    if (cur >= lines.length) break;
    starts.push(cur);
    cur++;
  }
  const all = () => [
    { lines: lines.map((text, i) => ({ no: i + 1, text })) },
  ];
  if (starts.length !== steps.length) return all();
  const rows: YamlRow[] = [];
  const push = (from: number, to: number, step?: Step, tone?: number) => {
    if (to > from) {
      const block = lines.slice(from, to);
      const nameLine = block.find((l) => /^\s*-\s+name\s*:/.test(l));
      rows.push({
        step,
        tone,
        caseName: nameLine
          ? nameLine
              .replace(/^\s*-\s+name\s*:\s*/, "")
              .replace(/^["']|["']$/g, "")
              .trim()
          : undefined,
        lines: block.map((text, k) => ({ no: from + k + 1, text })),
      });
    }
  };
  // 行边界 = 每条 case 的 `- name:` + 每一步的起始行：左侧的 case 名才会和
  // YAML 里那一行对齐，而不是挂在整段前置内容的顶上
  const bounds = [...new Set([0, ...caseStarts, ...starts, lines.length])].sort(
    (a, b) => a - b,
  );
  const stepAt = new Map(starts.map((start, i) => [start, i]));
  for (let k = 0; k < bounds.length - 1; k++) {
    const from = bounds[k];
    const to = bounds[k + 1];
    const si = stepAt.get(from);
    push(from, to, si === undefined ? undefined : steps[si], si);
  }
  // case 名那一行也归属到它下面的 case，气泡才不会断
  let caseNo = -1;
  for (const row of rows) {
    if (row.caseName) caseNo += 1;
    row.caseIndex = row.step?.case_index ?? (caseNo >= 0 ? caseNo : undefined);
  }
  return rows;
}

/** 缓存/深度定位只对 aiAct 生效；aiWaitFor 的 options 是另一套（超时等） */
export const CACHE_KIND = "aiAct";
export const TIMEOUT_KIND = "aiWaitFor";

export type StepOption = {
  /** null = 显式删掉 options.cacheable；false 写 cacheable: false */
  cache?: boolean | null;
  /** null = 显式删掉 options.deepLocate；false 写 deepLocate: false */
  deep?: boolean | null;
  /** aiWaitFor 的 options.timeoutMs；null = 不写这个键 */
  timeoutMs?: number | null;
  /** aiAct 的规划力度；balance 是框架默认，不写这个键 */
  effort?: "fast" | "balance" | "deepThink";
  /** 单步上下文：给这一步的额外事实/约束；空 = 删掉 */
  context?: string;
  /** aiAssert 的失败文案（步骤级键，不在 options 里） */
  message?: string;
};

const EFFORT_KINDS = new Set(["aiAct"]);
const CONTEXT_KINDS = new Set(["aiAct", "aiAssert", "aiWaitFor"]);
const MESSAGE_KINDS = new Set(["aiAssert"]);

/**
 * 这一步要写进 YAML 的东西：
 * - opts：options 下的键（value 为 null 表示删掉）
 * - stepKeys：与 prompt 同级的键（目前只有 aiAssert 的 message）
 */
export function optionSpec(
  kind: string,
  o: StepOption,
): { opts: Record<string, string | null>; stepKeys: Record<string, string | null> } | null {
  const opts: Record<string, string | null> = {};
  const stepKeys: Record<string, string | null> = {};
  if (kind === CACHE_KIND) {
    // 显式写 true/false：false 也要落盘，否则执行器按默认缓存策略跑
    if (o.cache !== undefined) opts.cacheable = o.cache === null ? null : String(o.cache);
    if (o.deep !== undefined) opts.deepLocate = o.deep === null ? null : String(o.deep);
  }
  if (kind === TIMEOUT_KIND && o.timeoutMs !== undefined) {
    opts.timeoutMs = o.timeoutMs == null ? null : String(o.timeoutMs);
  }
  if (EFFORT_KINDS.has(kind) && o.effort !== undefined) {
    // balance 是默认值：选它等于不要这个键
    opts.effort = o.effort === "balance" ? null : o.effort;
  }
  if (CONTEXT_KINDS.has(kind) && o.context !== undefined) {
    const text = o.context.trim();
    opts.context = text ? JSON.stringify(text) : null;
  }
  if (MESSAGE_KINDS.has(kind) && o.message !== undefined) {
    const text = o.message.trim();
    stepKeys.message = text ? JSON.stringify(text) : null;
  }
  if (!Object.keys(opts).length && !Object.keys(stepKeys).length) return null;
  return { opts, stepKeys };
}

/** 在一个步骤块里合并 options / 同级键：字符串简写会展开成块写法，空了整段删掉 */
export function mergeBlockOptions(
  block: string[],
  spec: { opts: Record<string, string | null>; stepKeys: Record<string, string | null> },
) {
  const { opts, stepKeys } = spec;
  const first = block[0];
  const indent = (first.match(/^\s*/) as RegExpMatchArray)[0].length;
  const childIndent = " ".repeat(indent + 4);
  const shorthand = /^\s*-\s*\w+\s*:\s*\S/.test(first);
  const entries = Object.entries(opts).filter(([, v]) => v !== null);
  const stepEntries = Object.entries(stepKeys).filter(([, v]) => v !== null);

  if (shorthand) {
    const m = first.match(/^(\s*-\s*\w+\s*:)\s*(.*)$/);
    if (!m) return;
    const flow = m[2].trim().startsWith("{") ? parseFlowMap(m[2]) : null;
    if (flow) {
      // 整行 flow 写法（- aiAct: { prompt: ..., options: {...} }）改成块写法后再合并
      const pairs = flow;
      const oi = pairs.findIndex(([k]) => k === "options");
      let optPairs: [string, string][] = [];
      if (oi >= 0) {
        optPairs = parseFlowMap(pairs[oi][1]) ?? [];
        pairs.splice(oi, 1);
      }
      const apply = (list: [string, string][], key: string, value: string | null) => {
        const idx = list.findIndex(([k]) => k === key);
        if (value === null) {
          if (idx >= 0) list.splice(idx, 1);
        } else if (idx >= 0) {
          list[idx] = [key, value];
        } else {
          list.push([key, value]);
        }
      };
      for (const [k, v] of Object.entries(stepKeys)) apply(pairs, k, v);
      for (const [k, v] of Object.entries(opts)) apply(optPairs, k, v);
      const next = [m[1]];
      for (const [k, v] of pairs) next.push(`${childIndent}${k}: ${v}`);
      if (optPairs.length) {
        next.push(
          `${childIndent}options:`,
          ...optPairs.map(([k, v]) => `${childIndent}  ${k}: ${v}`),
        );
      }
      block.splice(0, 1, ...next);
      return;
    }
    if (!entries.length && !stepEntries.length) return; // 本身没有这些键，没什么可删
    const next = [`${m[1]}`, `${childIndent}prompt: ${m[2]}`];
    next.push(...stepEntries.map(([k, v]) => `${childIndent}${k}: ${v}`));
    if (entries.length) {
      next.push(
        `${childIndent}options:`,
        ...entries.map(([k, v]) => `${childIndent}  ${k}: ${v}`),
      );
    }
    block.splice(0, 1, ...next);
    return;
  }

  // 与 prompt 同级的键（aiAssert 的 message）
  for (const [key, value] of Object.entries(stepKeys)) {
    const exact = block.findIndex((l) =>
      new RegExp(`^\\s{${indent + 4}}${key}\\s*:`).test(l),
    );
    if (value === null) {
      if (exact >= 0) block.splice(exact, 1);
    } else if (exact >= 0) {
      block[exact] = `${childIndent}${key}: ${value}`;
    } else {
      const optIdx = block.findIndex((l) => /^\s+options\s*:\s*$/.test(l));
      block.splice(optIdx >= 0 ? optIdx : block.length, 0, `${childIndent}${key}: ${value}`);
    }
  }

  const oi = block.findIndex((l) => /^\s+options\s*:\s*$/.test(l));
  if (oi >= 0) {
    const oIndent = (block[oi].match(/^\s*/) as RegExpMatchArray)[0].length;
    let j = oi + 1;
    while (
      j < block.length &&
      (block[j].trim() === "" ||
        (block[j].match(/^\s*/) as RegExpMatchArray)[0].length > oIndent)
    ) {
      j++;
    }
    const children = block.slice(oi + 1, j);
    const childKeyIndent =
      (children.find((l) => l.trim())?.match(/^\s*/) as RegExpMatchArray | null)?.[0]
        .length ?? oIndent + 2;
    for (const [key, value] of Object.entries(opts)) {
      const idx = children.findIndex((l) => new RegExp(`^\\s*${key}\\s*:`).test(l));
      if (value === null) {
        if (idx >= 0) children.splice(idx, 1);
      } else if (idx >= 0) {
        children[idx] = `${" ".repeat(childKeyIndent)}${key}: ${value}`;
      } else {
        children.push(`${" ".repeat(childKeyIndent)}${key}: ${value}`);
      }
    }
    if (!children.some((l) => l.trim())) {
      block.splice(oi, j - oi); // 空了就别留一个光秃秃的 options:
    } else {
      block.splice(oi + 1, j - oi - 1, ...children);
    }
    return;
  }
  if (!entries.length) return;
  block.push(
    `${childIndent}options:`,
    ...entries.map(([k, v]) => `${childIndent}  ${k}: ${v}`),
  );
}

function unquoteYaml(raw: string): string {
  const s = raw.trim();
  if (s.startsWith('"') && s.endsWith('"')) {
    try {
      return JSON.parse(s) as string;
    } catch {
      // 非法 JSON 字符串按原样展示，用户还能在 YAML 页签里改
    }
  }
  if (s.startsWith("'") && s.endsWith("'")) return s.slice(1, -1).replace(/''/g, "'");
  return s;
}

function readBlockValue(
  lines: string[],
  start: number,
  keyIndent: number,
  raw: string,
): { value: string; next: number } {
  const v = raw.trim();
  if (!/^[|>][-+0-9]*$/.test(v)) return { value: unquoteYaml(v), next: start };
  const body: string[] = [];
  let j = start + 1;
  let minIndent = Infinity;
  while (j < lines.length) {
    const l = lines[j];
    if (l.trim() === "") {
      body.push("");
      j++;
      continue;
    }
    const ind = (l.match(/^\s*/) as RegExpMatchArray)[0].length;
    if (ind <= keyIndent) break;
    minIndent = Math.min(minIndent, ind);
    body.push(l);
    j++;
  }
  while (body.length && body[body.length - 1] === "") body.pop();
  const stripped = body.map((l) =>
    l.trim() === "" ? "" : l.slice(Number.isFinite(minIndent) ? minIndent : 0),
  );
  return {
    value: v.startsWith(">") ? stripped.join(" ").replace(/\s+/g, " ").trim() : stripped.join("\n"),
    next: j - 1,
  };
}

function splitFlowEntries(inner: string): string[] {
  const out: string[] = [];
  let cur = "";
  let quote = "";
  let depth = 0;
  for (let i = 0; i < inner.length; i++) {
    const ch = inner[i];
    if (quote) {
      cur += ch;
      if (ch === "\\" && quote === '"' && i + 1 < inner.length) cur += inner[++i];
      else if (ch === quote) quote = "";
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      cur += ch;
      continue;
    }
    if (ch === "{" || ch === "[") depth++;
    else if (ch === "}" || ch === "]") depth--;
    if (ch === "," && depth === 0) {
      if (cur.trim()) out.push(cur.trim());
      cur = "";
      continue;
    }
    cur += ch;
  }
  if (cur.trim()) out.push(cur.trim());
  return out;
}

/** 解析 `{ a: 1, b: "x,y" }` 形式的 flow mapping，返回原始值文本 */
function parseFlowMap(raw: string): [string, string][] | null {
  const s = raw.trim();
  if (!s.startsWith("{") || !s.endsWith("}")) return null;
  const pairs: [string, string][] = [];
  for (const part of splitFlowEntries(s.slice(1, -1))) {
    const idx = part.indexOf(":");
    if (idx > 0) pairs.push([part.slice(0, idx).trim(), part.slice(idx + 1).trim()]);
  }
  return pairs;
}

function parseInlineOptions(raw: string, out: Record<string, string>): boolean {
  const pairs = parseFlowMap(raw);
  if (!pairs) return false;
  for (const [k, v] of pairs) out[k] = unquoteYaml(v);
  return true;
}

/**
 * 从步骤 YAML 块读回当前选项，卡片展示以 YAML 为唯一真相。
 * 同时支持块写法和 `- aiAct: { prompt: ..., options: {...} }` 整行 flow 写法。
 */
export function parseStepOptions(kind: string, block: string[]): StepOption {
  const out: StepOption = {};
  const first = block[0]?.match(/^(\s*)-\s+\S+\s*:\s*(.*)$/);
  if (!first) return out;
  const firstIndent = first[1].length;
  const fields: Record<string, string> = {};
  const flow = first[2].trim().startsWith("{") ? parseFlowMap(first[2]) : null;
  if (flow) {
    for (const [key, raw] of flow) {
      if (key === "options") parseInlineOptions(raw, fields);
      else if (key === "message") fields.__message = unquoteYaml(raw);
    }
  }
  let optionsIndent = -1;
  let childIndent = -1;
  for (let i = 1; !flow && i < block.length; i++) {
    const line = block[i];
    if (!line.trim() || line.trim().startsWith("#")) continue;
    const m = line.match(/^(\s*)([A-Za-z0-9_]+)\s*:\s*(.*)$/);
    if (!m) continue;
    const indent = m[1].length;
    const key = m[2];
    if (indent <= firstIndent) break;
    if (key === "options" && !m[3].trim()) {
      optionsIndent = indent;
      childIndent = -1;
      continue;
    }
    if (key === "options" && parseInlineOptions(m[3], fields)) continue;
    if (optionsIndent >= 0) {
      if (indent > optionsIndent) {
        if (childIndent < 0) childIndent = indent;
        if (indent === childIndent) {
          const { value, next } = readBlockValue(block, i, indent, m[3]);
          fields[key] = value;
          i = next;
        }
        continue;
      }
      optionsIndent = -1;
      childIndent = -1;
    }
    if (childIndent < 0) childIndent = indent;
    if (indent === childIndent && key === "message") {
      const { value, next } = readBlockValue(block, i, indent, m[3]);
      fields.__message = value;
      i = next;
    }
  }
  if (kind === CACHE_KIND) {
    if (fields.cacheable === "true") out.cache = true;
    else if (fields.cacheable === "false") out.cache = false;
    if (fields.deepLocate === "true") out.deep = true;
    else if (fields.deepLocate === "false") out.deep = false;
    if (fields.effort === "fast" || fields.effort === "deepThink" || fields.effort === "balance") {
      out.effort = fields.effort;
    }
  }
  if (kind === TIMEOUT_KIND && fields.timeoutMs) {
    const n = Number(fields.timeoutMs);
    if (Number.isFinite(n)) out.timeoutMs = n;
  }
  if (CONTEXT_KINDS.has(kind) && fields.context !== undefined) out.context = fields.context;
  if (MESSAGE_KINDS.has(kind) && fields.__message !== undefined) out.message = fields.__message;
  return out;
}

/** 把某个步骤的改动写回 YAML 文本（卡片控件走这里，不维护独立的选项状态） */
export function updateStepOption(
  yaml: string,
  steps: Step[],
  step: Step,
  patch: StepOption,
): string {
  return previewStepOptions(yaml, steps, { [`${step.case_index}:${step.index}`]: patch });
}

/** 把后端校验错误文本尽量定位到 YAML 行号（1-based；定位不到返回 null）。 */
export function yamlErrorLine(yaml: string, error: string): number | null {
  const lines = yaml.replace(/\n+$/, "").split("\n");
  const lineM = error.match(/第\s*(\d+)\s*行/);
  if (lineM) {
    const n = Number(lineM[1]);
    return n >= 1 && n <= lines.length ? n : null;
  }
  const caseM = error.match(/cases\[(\d+)\]/);
  if (caseM) {
    const ci = Number(caseM[1]);
    const caseStarts = lines
      .map((l, i) => (/^\s*-\s+name\s*:/.test(l) ? i : -1))
      .filter((i) => i >= 0);
    const start = caseStarts[ci];
    if (start == null) return null;
    const nextStart = caseStarts[ci + 1] ?? lines.length;
    const stepM = error.match(/第\s*(\d+)\s*步/);
    if (stepM) {
      const want = Number(stepM[1]) - 1;
      let seen = -1;
      for (let i = start + 1; i < nextStart; i++) {
        if (/^\s*-\s+[A-Za-z_][\w-]*\s*:/.test(lines[i])) {
          seen++;
          if (seen === want) return i + 1;
        }
      }
    }
    return start + 1;
  }
  const keyM = error.match(/未知的顶层字段\s+['"]([^'"]+)['"]/);
  if (keyM) {
    const re = new RegExp(`^${keyM[1].replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\s*:`);
    const i = lines.findIndex((l) => re.test(l));
    return i >= 0 ? i + 1 : null;
  }
  return null;
}

/** YAML 里的步骤节点数与解析出的 steps 是否一一对应；对不上时参数编辑无法定位应禁用了。 */
export function stepsAligned(yaml: string, steps: Step[]): boolean {
  if (!steps.length) return true;
  const lines = yaml.replace(/\n+$/, "").split("\n");
  let cur = 0;
  let found = 0;
  for (const s of steps) {
    const re = new RegExp(`^\\s*-\\s+${s.kind}\\s*:`);
    while (cur < lines.length && !re.test(lines[cur])) cur++;
    if (cur >= lines.length) break;
    found++;
    cur++;
  }
  return found === steps.length;
}

/**
 * 把单步选项实时画进 YAML 文本（右侧预览用）。
 * 真正执行时后端会用 YAML 解析器再写一次，这里只保证操作后立刻看得见结果。
 */
export function previewStepOptions(
  yaml: string,
  steps: Step[],
  opts: Record<string, StepOption>,
): string {
  if (!Object.keys(opts).length) return yaml;
  const lines = yaml.replace(/\n+$/, "").split("\n");
  const starts: number[] = [];
  let cur = 0;
  for (const s of steps) {
    const re = new RegExp(`^\\s*-\\s+${s.kind}\\s*:`);
    while (cur < lines.length && !re.test(lines[cur])) cur++;
    if (cur >= lines.length) break;
    starts.push(cur);
    cur++;
  }
  if (starts.length !== steps.length) return yaml;
  const caseStarts = lines.flatMap((l, i) => (/^\s*-\s+name\s*:/.test(l) ? [i] : []));
  for (let i = starts.length - 1; i >= 0; i--) {
    const step = steps[i];
    const o = opts[`${step.case_index}:${step.index}`];
    if (!o) continue;
    const spec = optionSpec(step.kind, o);
    if (!spec) continue;
    const start = starts[i];
    const nextCase = caseStarts.find((c) => c > start) ?? lines.length;
    const end = Math.min(starts[i + 1] ?? lines.length, nextCase);
    const block = lines.slice(start, end);
    while (block.length > 1 && !block[block.length - 1].trim()) block.pop();
    mergeBlockOptions(block, spec);
    lines.splice(start, end - start, ...block);
  }
  return lines.join("\n");
}

/**
 * 步骤类型的标签与解释。名字和语义来自执行器 @midscene/core 的节点定义
 * （test-runner-nodes.mjs 的 method/description），不是自己编的。
 */
export const NODE_LABELS: Record<string, [MsgKey, MsgKey]> = {
  aiAct: ["qa.step.aiAct.label", "qa.step.aiAct.desc"],
  aiTap: ["qa.step.aiTap.label", "qa.step.aiTap.desc"],
  aiInput: ["qa.step.aiInput.label", "qa.step.aiInput.desc"],
  aiAssert: ["qa.step.aiAssert.label", "qa.step.aiAssert.desc"],
  aiWaitFor: ["qa.step.aiWaitFor.label", "qa.step.aiWaitFor.desc"],
  aiQuery: ["qa.step.aiQuery.label", "qa.step.aiQuery.desc"],
  aiLocate: ["qa.step.aiLocate.label", "qa.step.aiLocate.desc"],
  aiScroll: ["qa.step.aiScroll.label", "qa.step.aiScroll.desc"],
  aiKeyboardPress: ["qa.step.aiKeyboardPress.label", "qa.step.aiKeyboardPress.desc"],
  aiLongPress: ["qa.step.aiLongPress.label", "qa.step.aiLongPress.desc"],
  aiPinch: ["qa.step.aiPinch.label", "qa.step.aiPinch.desc"],
  aiDragAndDrop: ["qa.step.aiDragAndDrop.label", "qa.step.aiDragAndDrop.desc"],
  evaluateJavaScript: ["qa.step.evaluateJavaScript.label", "qa.step.evaluateJavaScript.desc"],
  sleep: ["qa.step.sleep.label", "qa.step.sleep.desc"],
  recordToReport: ["qa.step.recordToReport.label", "qa.step.recordToReport.desc"],
  setAIContext: ["qa.step.setAIContext.label", "qa.step.setAIContext.desc"],
  runGherkinScenario: ["qa.step.runGherkinScenario.label", "qa.step.runGherkinScenario.desc"],
  gotoUrl: ["qa.step.gotoUrl.label", "qa.step.gotoUrl.desc"],
  callActionInActionSpace: ["qa.step.callActionInActionSpace.label", "qa.step.callActionInActionSpace.desc"],
};
