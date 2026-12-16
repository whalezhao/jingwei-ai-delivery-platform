# QA 界面按 aster-qa 信息架构重做 — 浏览器验证证据

- 分支：`feat/qa-menu-layout`（基于 main `184e936`）
- 环境：本机 vega 栈（web `localhost:8180`、qa-api `localhost:8100`、vega-db），前端用 `pnpm dev` 起在 `127.0.0.1:5173` 代理到本机 API
- 浏览器：Chrome 159 headless，CDP 驱动，1440 宽；菜单截图视口高 1320，其余 900
- 鉴权：本机 admin（person=1）vega HMAC token 写入 `localStorage.vega_token`

## 截图

| 页面 | 截图 |
| --- | --- |
| 侧边菜单分组（交付 8 项 / 测试总览 / 测试资产 / 测试执行 / 数据洞察） | ![菜单分组](./qa-layout/01-menu-groups.png) |
| 功能详情（`/qa/features/:fid`，Breadcrumb + 子功能 + 测试用例表） | ![功能详情](./qa-layout/02-feature-detail.png) |
| 功能列表（`/qa/features`） | ![功能列表](./qa-layout/03-feature-list.png) |
| 用例编辑独立页（`/qa/cases/:cid/edit`，元信息 + YAML + 校验侧栏 + 历史/版本） | ![用例编辑](./qa-layout/04-case-editor.png) |
| AI 生成用例独立页（`/qa/cases/new/:fid`） | ![AI 新建](./qa-layout/05-ai-draft-new.png) |
| AI 修改用例独立页（`/qa/cases/:cid/ai`，步骤预览 + YAML 校验） | ![AI 修改](./qa-layout/06-ai-draft-edit.png) |

## 路由/交互检查（真实浏览器）

- `/qa/projects`：菜单出现「交付 / 测试总览 / 测试资产 / 测试执行 / 数据洞察」分组；交付下工作台、需求池、开发任务、项目、研发组、人员、Claude执行器、集成中心 8 项齐全；旧「组织」里的重复「系统」入口已去掉，菜单只保留测试资产下的「系统」。
- `/qa/features/:fid`：功能详情对齐 aster-qa（返回系统、当前迭代 Tag、关联需求、子功能卡片、测试用例表格，操作为 AI 修改用例 / 编辑 / 历史版本 / 删除，启用 Switch 正常）。
- `/qa/features/:fid/cases/new`：手工新建用例为独立页面（非弹窗/抽屉），保存前校验 YAML。
- `/qa/cases/:cid/edit`：编辑为独立页面，校验侧栏可显示解析结果，另有「用 AI 修改」入口到 `/qa/cases/:cid/ai`。
- `/qa/cases/new/:fid`：AI 生成独立页面，左侧对话、右侧元信息 + 步骤/YAML 预览。
- `/qa/cases/:cid/ai`：AI 修改独立页面，能加载已有用例 YAML 并渲染步骤预览（截图示例：24 行，解析出 1 个用例）。
- `/qa/cases/:cid`：旧用例链接 302 到 `/qa/cases/:cid/edit`。
- `/systems`：旧路由重定向到 `/qa/projects`；`/systems/:id/qa`、`/systems/:id/qa/features/:fid` 仍可打开系统详情/功能详情。
- `/workbench` 等交付页面未受菜单改造影响；`pnpm run build` 与 `npx tsc --noEmit` 均通过。

## 说明

- 未新增数据库迁移，未改动 `qa/` 后端；仅 `web/` 前端调整（路由、菜单、页面实现、i18n）。
- 本机旧测试数据里有遗留 `tasks:` 顶层格式的用例，打开会显示「缺少顶层 cases 字段」校验提示（校验逻辑与 aster-qa 一致），不影响页面路由验证。
