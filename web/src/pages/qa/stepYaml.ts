/** 用例 YAML 步骤预览/单步选项的纯函数与常量（从原 QaFeature AI 弹窗中抽出，供 CaseDraft 页面复用）。 */
export const DEFAULT_YAML = "cases:\n  - name: 用例名\n    steps:\n      - aiAssert: 页面正常\n";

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
  cache?: boolean;
  deep?: boolean;
  /** aiWaitFor 的 options.timeoutMs；空 = 不写这个键 */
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
    if (o.cache !== undefined) opts.cacheable = o.cache ? "true" : null;
    if (o.deep !== undefined) opts.deepLocate = o.deep ? "true" : null;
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
export const NODE_LABELS: Record<string, [string, string]> = {
  aiAct: ["操作", "用自然语言描述目标，AI 自己决定并执行若干步"],
  aiTap: ["点击", "找到描述的元并点击一次"],
  aiInput: ["输入", "找到输入框并填入内容"],
  aiAssert: ["断言", "校验页面状态成立；不成立即判定这一步失败"],
  aiWaitFor: ["等待", "轮询页面，直到条件成立为止（可设超时）"],
  aiQuery: ["提取", "从当前页面提取结构化数据，不改变页面"],
  aiLocate: ["定位", "只定位元素并记录结果，不做任何操作"],
  aiScroll: ["滚动", "滚动页面或指定区域"],
  aiKeyboardPress: ["按键", "按下一个键或组合键"],
  aiLongPress: ["长按", "长按某个元素"],
  aiPinch: ["缩放", "双指放大或缩小"],
  aiDragAndDrop: ["拖拽", "把源元素拖到目标位置"],
  evaluateJavaScript: ["脚本", "执行一段 JavaScript 并记录返回值"],
  sleep: ["等待", "固定等待若干毫秒"],
  recordToReport: ["记录", "往测试报告里补文字或截图"],
  setAIContext: ["上下文", "设置后续调用共享的 AI 指导"],
  runGherkinScenario: ["场景", "执行一段 Gherkin 场景"],
  gotoUrl: ["打开", "打开指定地址"],
  callActionInActionSpace: ["动作", "调用平台或自定义动作"],
};
