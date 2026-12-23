# 方案评审结论摘要与完整报告阻塞项口径一致性验证（2026-12-23）

## 根因

需求方案快照面板的「方案评审结论」摘要用
`hasBlockerSection(report_md) = /^##\s*阻塞项/m.test(md)` 判断报告有无阻塞项，
只看报告里是否存在 `## 阻塞项` 标题，不看该节正文：

- 后端 `parse_findings` 对轻量评审报告按 `_light_blockers_body` +
  `_light_section_is_empty` 解析，`## 阻塞项` 下写「无」/空章节 = 明确无阻塞，
  `blocker_count=0`、`findings=[]`；
- 前端摘要因标题存在仍命中 `hasBlockerSection`，`blockers=0` 且无标题可列时落到
  `planReviewReportHint`「报告包含阻塞项，请查看完整报告」，并渲染红色的
  `.rc-plan-review-blockers-title`「阻塞项」；
- 完整报告抽屉直接渲染 `report_md` 原文，同一份报告显示「阻塞项：无」。

「建议」章节由后端在下一个同级标题处截断，未计入阻塞项；问题出在前端仅凭标题存在
判定阻塞，未与后端「空/无占位词不算阻塞」的口径对齐。

## 改动

- 新增 `web/src/pages/planReviewModel.ts`：`reportHasBlockerEntries` /
  `reviewHasBlockers`，`## 阻塞项` 一节按标题级别截断（不把 `## 建议` 算进来），
  忽略空行及 `无`/`无阻塞项`/`None`/`N/A` 等占位词（与后端
  `_LIGHT_EMPTY_VALUES` 对齐）；同时兼容 `blockers` 计数与 Blocker findings。
- `web/src/pages/RequirementChat.tsx` 摘要改用 `reviewHasBlockers` 统一判定：
  有阻塞项展示红色标题与阻塞项列表，无阻塞项展示「评审通过，可定稿并进入任务池」。
- 新增 `web/tests/planReviewModel.test.ts` 覆盖无阻塞占位词、仅建议、真实阻塞条目、
  findings/计数兜底等场景。

## 真 e2e

隔离 compose 项目（真实 `db + api + web` 容器，独立 PG 卷；`web` 镜像由当前分支源码构建）。
共享 `http://127.0.0.1:8180` 被另一路部署占用，本次隔离栈发布在 `8380`。

`verify.cjs` 通过真实 HTTP API + 页面按钮完成：

1. 创建 Bug 需求、认领、落方案版本；
2. 真实页面点击「发起轻量评审」，用真实 `/api/runner/next` + `/api/runner/tasks/{id}/result`
   协议回调评审结果（不直接改库，不传结构化 findings，由后端真实解析报告 Markdown）；
3. 场景 A（无阻塞）：报告写 `## 阻塞项 / 无` + `## 建议 / ...`，确认摘要不报红、
   展示通过提示，完整报告显示「无」；
4. 场景 B（有阻塞）：报告写 1 条阻塞项 + 2 条建议，确认摘要红色标题下只列 1 条阻塞项、
   不把建议算作阻塞，完整报告与摘要一致。

### 结果（`results.json`）

| 场景 | API 返回 | 页面摘要 | 完整报告 |
|---|---|---|---|
| 无阻塞（`## 阻塞项 / 无` + 2 条建议） | `blockers=0`，`findings=[]`，`report_md` 含阻塞项「无」 | 无红字阻塞标题/提示，显示「评审通过，可定稿并进入任务池」 | 「阻塞项 无」+ 建议两条 |
| 有阻塞（1 条阻塞 + 2 条建议） | `blockers=1`，`findings=[1 条 Blocker]` | 红色「阻塞项」下仅列「缺少历史数据回填方案」（不含建议） | 同一阻塞项 + 建议两条 |

浏览器 console error：0。截图：`pass-summary.png`、`pass-report.png`、
`blockers-summary.png`、`blockers-report.png`。

复跑：

```bash
docker compose -p vega-e2e-planfix --env-file /tmp/plan-review-fix-e2e/e2e.env \
  -f docker-compose.yml -f /tmp/plan-review-fix-e2e/override.yml up -d --no-build db api web
E2E_BASE=http://127.0.0.1:8380 E2E_SYSTEM_ID=1 node e2e-evidence/plan-review-blocker-consistency-2026-12-23/verify.cjs
```

（隔离栈使用 `vega-api:plan-review-fix` / `vega-web:plan-review-fix`，均由当前分支源码构建；系统用 seed SQL 预置。）
