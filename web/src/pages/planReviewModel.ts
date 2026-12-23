/** 方案评审结论的纯逻辑：摘要与完整报告共用「是否有阻塞项」判定（无 React / i18n 依赖）。 */

export interface PlanReviewLike {
  blockers?: number | null;
  findings?: unknown;
  report_md?: string | null;
}

// 与后端 parse_findings 的 _LIGHT_EMPTY_VALUES 保持同一口径。
const BLOCKER_EMPTY_VALUES = new Set([
  "无",
  "无阻塞项",
  "无阻塞",
  "无问题",
  "没有",
  "没有阻塞项",
  "没有阻塞",
  "none",
  "n/a",
  "na",
  "nil",
]);

function headingOf(line: string): { level: number; title: string } | null {
  const m = /^(#{1,6})[ \t]+(.*\S)[ \t]*$/.exec(line.trim());
  if (!m) return null;
  return { level: m[1].length, title: m[2].trim().replace(/[:：]+$/, "").trim() };
}

/** 取 `## 阻塞项` 一节的正文；没有该标题返回 null（不把 `## 建议` 等其他章节算进来）。 */
function blockerSectionBody(md: string): string | null {
  const lines = md.split(/\r?\n/);
  let start = -1;
  let level = 0;
  for (let i = 0; i < lines.length; i++) {
    const h = headingOf(lines[i]);
    if (h?.title === "阻塞项") {
      start = i;
      level = h.level;
      break;
    }
  }
  if (start < 0) return null;
  const body: string[] = [];
  for (let i = start + 1; i < lines.length; i++) {
    const h = headingOf(lines[i]);
    if (h && h.level <= level) break;
    body.push(lines[i]);
  }
  return body.join("\n");
}

function isBlockerPlaceholder(line: string): boolean {
  const s = line
    .trim()
    .replace(/^[-*+][ \t]+/, "")
    .replace(/^\d+[.、)][ \t]+/, "")
    .trim()
    .replace(/^[*_`\s]+|[*_`\s]+$/g, "")
    .replace(/^[。.：:；;()（）[\]【】\s]+|[。.：:；;()（）[\]【】\s]+$/g, "")
    .toLowerCase();
  return !s || BLOCKER_EMPTY_VALUES.has(s);
}

/** 报告 `## 阻塞项` 一节里是否有真实条目；空章节或「无」等占位词不算阻塞。 */
export function reportHasBlockerEntries(md?: string | null): boolean {
  if (!md) return false;
  const body = blockerSectionBody(md);
  if (body == null) return false;
  return body.split(/\r?\n/).some((line) => !isBlockerPlaceholder(line));
}

/** 摘要与完整报告统一口径：blockers 计数、Blocker findings、报告阻塞项条目任一为真即视为有阻塞项。 */
export function reviewHasBlockers(review?: PlanReviewLike | null): boolean {
  if (!review) return false;
  const findings = Array.isArray(review.findings) ? review.findings : [];
  const hasBlockerFinding = findings.some(
    (f: any) => String(f?.severity || "").toLowerCase() === "blocker",
  );
  return (
    (review.blockers || 0) > 0 || hasBlockerFinding || reportHasBlockerEntries(review.report_md)
  );
}
