# CRG 综合 MR 评审 e2e 证据（2026-12-18）

环境：本机 kiri Docker，compose 项目 `vega`（`http://127.0.0.1:8180`）。用当前 worktree 构建的 api/runner/web 镜像验证，复用了测试仓库 `base-services/cap/backend/app-cisdigital-cap-cache-center`（GitLab project 14237）。

## 触发对象

- MR：`!59` <https://git.cisdigital.cn/base-services/cap/backend/app-cisdigital-cap-cache-center/-/merge_requests/59>
- 分支：`e2e/crg-review-20261218` → `master`
- head sha：`8797ecdde0cd8ada74df4ef155d3baa2651519d1`
- 改动：`ZipBombGuard.java` 把单条目解压大小内联判断提取为 `validateEntrySize(long, Limits)`，并同步修改 `validate` 调用点（1 个文件、3 个 CRG 变更符号）。
- 触发方式：向 `POST /webhooks/gitlab` 发送 Merge Request Hook（真实 `X-Gitlab-Token`），后台经 GitLab API 读取 MR changes/detail 后入队 `runner_task` 41（type=`mr_review`）。
- 执行结果：`runner_task` 41 = `done`；`mr_review` id=9（`!59` / `8797ecdd`）= `approve`，`summary` 长度 6683 字符。

## 报告核验

- 标题：`# 🤖 Vega AI MR 评审报告`
- 结论：`✅ 可批准（approve）`，`gate` 随 CI 状态落库；风险评分 **37.4 / 100 · 低**。
- 结构：一、变更摘要（文件/符号行号）；二、爆炸范围（受影响文件 2、符号 5、依赖边 CALLS 11 / CONTAINS 10 / IMPORTS_FROM 2、上游 `ExcelTransferSupportService.validateZipBombGuard`、下游 21 个调用点、受影响流程 `importRules` 0.77 / `importServers` 0.76、测试缺口 3、回归面）；三、风险评分（六维确定性表格 + 公式 + “模型不可改分”）；四、发现与建议（按严重程度排序，CRG 自动发现 5 条 + AI 0 条）；五、评审结论。
- 风险分项：爆炸范围 1.5 / 测试覆盖 12.0 / 安全敏感 6.0 / 流程与耦合 4.6 / 变更规模 1.3 / CRG 节点风险 12.0 = 37.4。
- 接口校验：`GET /api/integrations/mr-reviews?q=e2e` 返回 1 条，`summary` 全文 6683 字符，前端列表可点「查看报告」打开 Markdown 抽屉。

报告摘录（爆炸范围）：

```markdown
### 2.1 影响面总览
- 受影响文件：2 个（含直接/间接依赖）；受影响符号：5 个
- 依赖边：CALLS 11、CONTAINS 10、IMPORTS_FROM 2（共 23 条）
- 受影响文件 Top：ExcelTransferSupportService.java（4 符号）、ExcelExportResponseMapper.java（1 符号）

### 2.2 调用链上下游
- ZipBombGuard.validate ← ExcelTransferSupportService.validateZipBombGuard
- ZipBombGuard.validateEntrySize ← ZipBombGuard.validate
- ZipBombGuard.validate 下游 21 个调用点；相关测试 无

### 2.3 受影响执行流程
- importRules（关键度 0.77，深度 6，56 节点/14 文件）
- importServers（关键度 0.76，深度 6，32 节点/9 文件）
```

## 截图

| 场景 | 截图 |
|---|---|
| 集成中心 MR 评审抽屉：报告头部、结论、风险评分、变更摘要与爆炸范围 | ![drawer top](./crg-mr-review-2026-12-18/drawer-top.png) |
| 抽屉滚动到第三节：风险评分确定性表格与计算规则 | ![drawer risk](./crg-mr-review-2026-12-18/drawer-risk.png) |

## 原始文件

- 完整报告：`e2e-evidence/crg-mr-review-2026-12-18/mr-review-59-report.md`
- runner 日志摘录：`e2e-evidence/crg-mr-review-2026-12-18/runner.log`
- 复现查询：
  ```sql
  select id,mr_iid,head_sha,verdict,length(summary),summary
  from mr_review where id=9;
  select id,type,status from runner_task where id=41;
  ```
