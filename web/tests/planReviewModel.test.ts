import test from "node:test";
import assert from "node:assert/strict";
import {
  reportHasBlockerEntries,
  reviewHasBlockers,
} from "../src/pages/planReviewModel.ts";

test("empty blocker section with 无 is not a blocker (matches backend parse_findings)", () => {
  const md = `## 阻塞项
无

## 建议
- 命名可以更清晰
- 补充一条回滚测试`;
  assert.equal(reportHasBlockerEntries(md), false);
  assert.equal(
    reviewHasBlockers({ blockers: 0, findings: [], report_md: md }),
    false,
  );
});

test("various explicit no-blocker placeholders are not blockers", () => {
  for (const value of ["无阻塞项", "没有阻塞项", "None", "N/A", "- 无。", "1. 无"]) {
    assert.equal(
      reportHasBlockerEntries(`## 阻塞项\n${value}\n\n## 建议\n- 略`),
      false,
      value,
    );
  }
  assert.equal(reportHasBlockerEntries("## 阻塞项\n\n## 建议\n- 略"), false);
});

test("suggestions section content is never counted as blockers", () => {
  const md = `## 阻塞项
无

## 建议
- 接口字段命名建议统一
- 建议补充边界条件测试`;
  assert.equal(reportHasBlockerEntries(md), false);
  assert.equal(reviewHasBlockers({ blockers: 0, findings: [], report_md: md }), false);
});

test("real blocker entries are detected even without blockers count/findings", () => {
  const md = `## 阻塞项
- **位置**：方案 3.2
  - **问题**：缺少历史数据回填方案

## 建议
- 命名可以更清晰`;
  assert.equal(reportHasBlockerEntries(md), true);
  assert.equal(reviewHasBlockers({ blockers: 0, findings: [], report_md: md }), true);
});

test("blockers count or Blocker finding alone is enough", () => {
  assert.equal(reviewHasBlockers({ blockers: 2, findings: [], report_md: "## 阻塞项\n无" }), true);
  assert.equal(
    reviewHasBlockers({
      blockers: 0,
      findings: [{ severity: "Blocker", title: "契约不一致" }],
      report_md: "## 阻塞项\n无",
    }),
    true,
  );
  assert.equal(
    reviewHasBlockers({
      blockers: 0,
      findings: [{ severity: "Major", title: "建议项" }],
      report_md: "## 阻塞项\n无",
    }),
    false,
  );
});

test("report without a blocker heading has no report-derived blockers", () => {
  assert.equal(reportHasBlockerEntries("# 评审报告\n\n## 建议\n- 略"), false);
  assert.equal(reportHasBlockerEntries(""), false);
  assert.equal(reportHasBlockerEntries(null), false);
});
