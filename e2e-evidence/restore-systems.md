# 恢复经纬「系统」入口并去除 QA 重复系统页 — 浏览器验证证据

- 分支：`fix/restore-systems-menu`（基于 main `c3a4e3c`）
- 环境：本机 docker compose 栈 `http://127.0.0.1:8180`（`vega-web-1`、`vega-api-1`、`vega-qa-api-1` 等），浏览器 Chrome（agent-browser 驱动）
- 鉴权：本机 admin 账号登录后访问
- 前端构建：`VITE_QA_API_BASE=http://localhost:8100 pnpm build` 通过；因本机 `docker compose build web` 卡在镜像里的 pnpm 安装源，验证时将构建产物同步到运行中的 `vega-web-1` 静态目录（仅验证手段，未改部署配置）

## 截图

| 页面 | 截图 |
| --- | --- |
| 原经纬系统页 `/systems`：侧栏「组织」下 项目/研发组/系统/人员；系统列表显示功能数/用例数 | ![系统页](./restore-systems/01-systems-page.png) |
| 系统页操作列：进入该系统 QA（功能测试） | ![系统页操作](./restore-systems/02-systems-actions.png) |
| 系统 QA 页 `/systems/3/qa`（`QaSystem`，返回系统列表 → `/systems`，QA 子导航不再有系统/项目重复入口） | ![系统 QA](./restore-systems/03-system-qa.png) |
| 功能详情 `/qa/features/:fid`（面包屑 系统 → 当前系统 → 功能；返回系统指向 `/systems/:id/qa`） | ![功能详情](./restore-systems/04-feature-detail.png) |
| 用例编辑 `/qa/cases/:cid/edit`（YAML 校验「解析出 1 个用例」） | ![用例编辑](./restore-systems/05-case-edit.png) |
| AI 修改用例 `/qa/cases/:cid/ai`（加载已有 YAML、步骤预览、模型配置可用） | ![AI 修改](./restore-systems/06-case-ai-modify.png) |
| AI 生成用例 `/qa/cases/new/:fid`（新建页、功能选择、步骤预览占位） | ![AI 生成](./restore-systems/07-case-ai-generate.png) |
| 旧设置链接 `/qa/projects/3/settings` 仍打开原项目设置页（无 404） | ![旧设置页](./restore-systems/08-legacy-project-settings.png) |
| QA 功能列表 `/qa/features`（系统列链接到 `/systems/:id/qa`） | ![功能列表](./restore-systems/09-qa-features-list.png) |

## 真实浏览器走查记录

- 侧栏：只有「组织」分组下的一个「系统」入口（`/systems`）；「测试资产」下只有「功能」；原 QA 重复的「系统」菜单已移除。分组为 交付（工作台/需求池/开发任务/Claude执行器/集成中心）、测试总览（总览）、测试资产（功能）、测试执行（测试任务/执行记录/流程编排/调试器/执行器）、数据洞察（统计）、组织（项目/研发组/系统/人员）。
- `/systems`：渲染原 `Systems` 组件（71 条系统），显示每个系统的功能数与用例数（如 data-sync 3 功能 / 3 用例）；每行「功能测试」进入 `/systems/:id/qa`。
- `/systems/3/qa`：`QaSystem` 正常加载，面包屑/返回系统列表指向 `/systems`；点击「返回系统列表」回到 `/systems`。
- 功能 → 用例链路：`/systems/3/qa` 点击功能进入 `/qa/features/bea6e500-c4da-4878-950e-1df576e55c0d`；点击用例「编辑」进入 `/qa/cases/3329d6f6-7ecb-43a5-97b1-5daca3b247ab/edit`；点击「用 AI 修改」进入 `/qa/cases/3329.../ai` 并加载 24 行 YAML；从功能进入「AI 生成用例」打开 `/qa/cases/new/bea6...`。功能详情「返回系统」指向 `/systems/3/qa`，面包屑「系统」指向 `/systems`。
- 旧链接兼容（真实浏览器直接打开，无 404）：
  - `/qa/projects` → `/systems`
  - `/qa/projects/3` → `/systems/3/qa`
  - `/qa/projects/3?tab=config` → `/systems/3/qa?tab=config`（保留 query，模型配置 tab 生效）
  - `/qa/projects/3/settings` → 原项目设置页正常渲染（沿用全局项目上下文，未选项目时提示「请先选择项目」，与改造前行为一致）
- Console/JS 错误：对 `/systems`、`/systems/3/qa`、`/qa/features`、`/qa/features/:fid`、`/qa/cases/:cid/edit`、`/qa/cases/:cid/ai`、`/qa/cases/new/:fid`、`/qa/projects`、`/qa/projects/3`、`/qa/projects/3/settings`、`/qa/projects/3?tab=config` 逐页检查浏览器错误与 console，均无 error/uncaught exception。

## 说明

- 仅改动 `web/` 前端（路由、侧栏菜单、系统页 QA 统计、页面内链），未新增迁移、未改 `qa/` 后端、未部署 246。
- 旧 `/qa/projects` 路由及 `/qa/projects/:pid/settings` 设置页保留；`QaProjects` 重复列表组件已删除。
- AI 生成/AI 修改页面可正常打开与解析 YAML；在本机对「AI 修改」实际点击发送时，模型上游 `http://112.7.55.4:18000/v1` 断开连接，界面提示「模型服务连接中断，请稍后重试」，无前端 console error。该端点不可达是本机环境的已知限制（见 `e2e-evidence/qa-core-sync-e2e.md` 第 45 行），与本次菜单/路由改动无关。
