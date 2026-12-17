# 侧栏收敛为三组（交付 / 测试 / 组织）— 浏览器验证证据

- 分支：`feature/refactor-sidebar-three-groups`（基于 main `74debe8`）
- 环境：本机 vega 栈（`127.0.0.1:8180`），前端 `pnpm dev` 起在 `127.0.0.1:5173` 代理本机 API
- 浏览器：agent-browser（Chrome headless），视口 1440×1320；本机 admin（person=1）token 写入 `localStorage.vega_token`
- 前端构建：`cd web && pnpm build` 通过

## 截图

| 页面 | 截图 |
| --- | --- |
| 侧栏三组：交付（5 项）/ 测试（8 项）/ 组织（4 项） | ![侧栏三组](./three-groups/01-sidebar-three-groups.png) |
| 测试 → 总览 `/qa` | ![测试总览](./three-groups/02-qa-overview.png) |
| 测试 → 功能 `/qa/features` | ![功能](./three-groups/03-qa-features.png) |
| 测试 → 统计 `/qa/stats` | ![统计](./three-groups/04-qa-stats.png) |
| 组织 → 系统 `/systems` | ![系统](./three-groups/05-systems.png) |

## 真实浏览器检查

- 侧栏分组与顺序（`nav-weave` 内实际渲染）：
  - 交付：工作台 / 需求池 / 开发任务 / Claude执行器 / 集成中心
  - 测试：总览 / 功能 / 测试任务 / 执行记录 / 流程编排 / 调试器 / 执行器 / 统计
  - 组织：项目 / 研发组 / 系统 / 人员
- 原「测试总览 / 测试资产 / 测试执行 / 数据洞察」分组标题已移除，测试组采用扁平列表。
- 逐项点击侧栏 17 个菜单项均跳转到对应路由且页面正常渲染：
  - 交付：`/workbench`、`/reqs`、`/tasks`、`/nodes`、`/integrations`
  - 测试：`/qa`、`/qa/features`、`/qa/tasks`、`/qa/executions`、`/qa/flows`、`/qa/debuggers`、`/qa/workers`、`/qa/stats`
  - 组织：`/projects`、`/groups`、`/systems`、`/people`
- 英文界面分组标题：`DELIVERY` / `TESTING` / `ORGANIZATION`。
- 旧链接兼容：直接访问 `/qa/projects` 仍重定向到 `/systems`；`/systems` 原系统页正常打开。
- 路由、页面内容、权限未改动。

## 说明

- 仅改动 `web/src/App.tsx` 与 `web/src/i18n/locales/{zh,en}.ts`（菜单分组归属、分组顺序、分组标题文案）。
- 本机运行中的 `vega-api-1` 容器 `/api/workbench` 返回 500：`column dev_task.dispatch_error does not exist`（容器镜像迁移与当前 DB 不同步），属本机环境既有问题，与本次仅前端菜单改动无关；工作台页仍可正常打开。
