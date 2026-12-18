# 系统详情页时间线 e2e 验收 — 2026-12-18

- 验收对象：分支 `feature/feat-system-detail-timeline`（起点 `589d6bd`）—— 系统详情页定稿时间线（需求节点 / 方案节点）
- 环境：本机临时 API（FastAPI + SQLite 种子库，`127.0.0.1:18000`，关闭调度器）+ Vite dev server（`http://localhost:5174`，`/api` 代理到临时 API）；真实浏览器 Playwright headless Chromium（1440×900 桌面 + 390×844 窄屏）
- 种子数据：系统「告警中心」（`ops/alert-center`，`ALERT`）下 3 个需求，覆盖：主仓定稿需求文档 + 定稿方案、跨仓关联需求（`RequirementSystem`）、无 H1 的方案（名称兜底）以及非定稿草稿不出现
- 原始数据：`e2e-evidence/system-detail-timeline-2026-12-18/result.json`、`web_checks.cjs`
- 截图：`e2e-evidence/system-detail-timeline-2026-12-18/01-*.png` ~ `06-*.png`

## 一、结论

**通过。** 真实浏览器登录 → 系统列表「定稿时间线」入口 → 系统详情时间线，两类节点、最终定稿名、版本号、时间倒序全部正确；点击需求节点/方案节点均在页面内右侧抽屉只读打开对应文档，markdown 正常渲染，方案正文的 `<!-- vega:plan:begin -->` 标记已被剥除；桌面与窄屏均无横向溢出，`failed=[]`、`consoleErrors=[]`。

## 二、页面与接口检查

1. **系统列表入口**（`01-systems-entry.png`）
   - `GET /systems` 表格行操作区新增「定稿时间线」按钮，点击进入 `/systems/1`。
2. **系统详情时间线**（`02-timeline.png`）
   - 标题「告警中心」，副标题 `ops/alert-center` + `ALERT`，右上角「返回系统列表」。
   - 时间线共 6 个定稿节点（3 需求定稿 + 3 方案定稿），按时间倒序：
     1. 方案定稿 V1 `REQ-ALERT-2612-002` — 值班排班表导出 技术方案（定稿名兜底：方案无 H1）
     2. 需求定稿 V1 `REQ-ALERT-2612-002` — 值班排班表导出（文件名 `值班排班表导出.txt`）
     3. 方案定稿 V2 `REQ-GW-2612-001` — `REQ-GW-2612-001《网关限流规则下发》技术方案`（跨仓关联需求，H1 定稿名）
     4. 方案定稿 V3 `REQ-ALERT-2612-001` — `REQ-ALERT-2612-001《告警收敛与静默策略升级》技术方案`
     5. 需求定稿 V1 `REQ-GW-2612-001` — 网关限流规则下发
     6. 需求定稿 V2 `REQ-ALERT-2612-001` — 告警收敛与静默策略升级（文件名 `需求说明书 V2.md`）
   - 非定稿草稿（`需求说明书 V1.md`、方案初稿）未出现在时间线。
3. **点击需求节点**（`03-requirement-doc.png`）
   - 抽屉头部：`需求定稿` 徽标、`V2`、需求编号、时间、文件名 `需求说明书 V2.md`。
   - 正文通过 `GET /api/systems/1/timeline/doc/2` 读取并渲染 markdown（目标/验收标准等）。
4. **点击方案节点**（`04-plan-doc.png`）
   - 抽屉头部：`方案定稿` 徽标、`V3`、需求编号、时间。
   - 正文通过 `GET /api/systems/1/timeline/plan/2` 读取；开头 `<!-- vega:plan:begin -->` 已剥离，H1 与「总体设计 / 核心改动 / 风险与回滚」正常渲染。
5. **跨仓关联需求**（`05-related-req-doc.png`）
   - 主仓为「告警网关」的需求经 `RequirementSystem` 关联到「告警中心」，其需求节点也进入时间线且可读。
6. **窄屏 390×844**（`06-timeline-mobile.png`）
   - 时间线卡片正常换行，`document.scrollWidth - innerWidth = 0`（无横向溢出）。

## 三、接口实测（`result.json`）

| 请求 | 结果 |
|---|---|
| `POST /api/auth/login` | 200 |
| `GET /api/systems/1/timeline` | 200，返回 6 个节点（需求/方案两类） |
| `GET /api/systems/1/timeline/doc/2` | 200，需求定稿正文 |
| `GET /api/systems/1/timeline/plan/2` | 200，方案定稿正文（标记已剥离） |
| `GET /api/systems/1/timeline/doc/3` | 200，关联仓需求定稿正文 |

> 说明：需求列表页会调用独立 QA 服务的 `/api/requirement-test-summaries` 与 `/api/systems/feature-case-counts`；本次临时环境未起 QA，e2e 脚本对这两个无关请求做了空响应拦截，避免 QA 401 触发全局登出，不影响时间线接口与页面的真实性。

## 四、自动化测试与构建

- `cd api && uv run pytest -q`：351 passed（含新增 `api/tests/test_system_timeline.py`，覆盖时间线排序、定稿名/版本、跨仓需求、非认领普通用户只读、草稿 404、标记剥离）。
- `cd web && pnpm build`：通过（`tsc -b && vite build`）。
- `e2e-evidence/system-detail-timeline-2026-12-18/web_checks.cjs`：`pass=true`，`failed=[]`，`consoleErrors=[]`，`mobileOverflow=0`。

## 五、已知口径/限制

1. **时间取各定稿记录的 `created_at`**：现有表没有 `finalized_at` 字段，且要求不做 DB 迁移；需求文档节点取定稿文档版本创建时间，方案节点取定稿方案版本创建时间。
2. **方案节点名取定稿方案的第一个 H1**（去掉 `#` 与强调符）；若定稿方案没有 H1，兜底为「需求名 技术方案」。
3. **范围包含主仓和关联仓需求**：`Requirement.system_id = 系统` 或 `RequirementSystem` 关联到该系统的需求都进入时间线。
