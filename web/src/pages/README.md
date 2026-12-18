# Pages

## Overview
路由页面层，共 20 个默认导出组件，覆盖需求池与方案对话、工作台/任务、QA 测试域、组织与系统配置、登录等。页面通过 `src/api.ts`（vega）与 `src/qa.ts`（qa 服务）取数，普遍采用“挂载加载 + 定时轮询 + 变更后重载”的模式。

## Interface
- 需求与对话：`RequirementChat`（`/reqs/:id`）；导出 `openStream`、`buildChain`、`agentBoard`、`splitPlanBlocks`、`ToolChain` 等供 `TaskDetail` 复用 — [RequirementChat.tsx:RequirementChat], [RequirementChat.tsx:openStream], [RequirementChat.tsx:buildChain]
- 工作台：`Workbench`（flow/stats 两个 Tab）、`WorkbenchFlow`（G6 流程图，导出 `flowCls`/`Req`/`Task`/`Mr`） — [Workbench.tsx:Workbench], [WorkbenchFlow.tsx:WorkbenchFlow]
- 任务：`Tasks`（导出 `STATUS` 映射）、`TaskDetail`（`/tasks/:id`） — [Tasks.tsx:Tasks], [TaskDetail.tsx:TaskDetail]
- QA：`QaSystem`、`QaFeature`、`QaTasks`、`QaExecution`、`QaReport`、`QaWorkers` — [QaSystem.tsx:QaSystemPage], [QaFeature.tsx:QaFeaturePage], [QaTasks.tsx:QaTasks], [QaExecution.tsx:QaExecutionPage], [QaReport.tsx:QaReport], [QaWorkers.tsx:QaWorkersPage]
- 组织与配置：`CodeStats`、`Groups`、`Integrations`、`Nodes`、`People`、`Projects`、`Requirements`、`Systems` — [CodeStats.tsx:CodeStats], [Groups.tsx:Groups], [Integrations.tsx:Integrations], [Nodes.tsx:Nodes], [People.tsx:People], [Projects.tsx:Projects], [Requirements.tsx:Requirements], [Systems.tsx:Systems]
- 登录：`Login` — [Login.tsx:Login]

## Invariants
- `RequirementChat` 的对话模式由状态与文档决定：`claimed` 且（bug 或已有定稿文档）为 plan，否则 requirement；`planFinal` 为 confirmed/archived/online — [RequirementChat.tsx:chatMode], [RequirementChat.tsx:chatable]
- SSE 用 40s 无字节看门狗判超时，2s 后重连；连续失败且缓冲为空才显示连接丢失 — [RequirementChat.tsx:STALE_MS]
- `liveEvts` 在每次发送与 ready/plan_done 后清空，避免同一轮链被画两次 — [RequirementChat.tsx:setLiveEvts]
- 只有最后一条包含 `<!-- vega:ask:begin -->` 的助手消息可点击 — [RequirementChat.tsx:lastAskId]
- 附件上限 10 个、单个 10MB；权限模式 default/acceptEdits/bypassPermissions，effort 为 follow/low/medium/high/xhigh/max，follow 发送 null — [RequirementChat.tsx:MAX_ATTACHMENTS], [RequirementChat.tsx:PERM_MODES]
- `WorkbenchFlow` 仅在尺寸/内容宽度变化时才重新 fit（2px 死区），否则只 `setData` 以保留用户缩放/平移 — [WorkbenchFlow.tsx:apply]
- 节点顺序：bug 为 plan→dev，其余 doc→plan→dev；`review_on` 追加 review/ci，`merge_on` 追加 merge，`deploy_on` 追加 deploy，online 追加 test — [WorkbenchFlow.tsx:nodeKeys]
- 列表轮询：Workbench/Tasks 5s，TaskDetail 详情 5s、事件 3s，Nodes 10s，QaExecution AI 诊断 4s，QaCaseDraft 草稿自动保存 — [Workbench.tsx:load], [Tasks.tsx:load], [TaskDetail.tsx:reload], [Nodes.tsx:useEffect], [QaCaseDraft.tsx:useEffect]
- `TaskDetail` 403 后停止两个轮询；只有 `queued/running/pushed` 才建立 SSE — [TaskDetail.tsx:denied], [TaskDetail.tsx:LIVE_STATUSES]
- QA 页面状态机：调试弹窗轮询 playground 会话直到 ready/failed，并在 iframe 内按 `qa-prefix` 逐步重放（可停止/续放/单步重试）；报告轮询仅在 queued/preparing/running/parsing 时继续 — [QaDebugModal.tsx], [QaReport.tsx:ACTIVE]
- QA 任务环境取所选 feature 系统环境的交集，默认环境 `默认` 不参与；选择失效时回退默认 — [QaTasks.tsx:useEffect]
- `QaExecution` 的 AI 诊断每次挂载最多自动触发一次，且仅在存在失败时 — [QaExecution.tsx:autoTried]
- 管理页删除均走 `confirm(danger)`，权限动作以 `isAdmin()` 或本人（`vega_me`）为界 — [Groups.tsx:columns], [People.tsx:save], [Systems.tsx:columns]
- 空的需求列表触发 `flashBall("12", 3600)` — [Requirements.tsx:load]

## Side Effects
- vega API：`/api/requirements/*`（detail/docs/plan stream/messages/attachments/review/claim）、`/api/dev-tasks`、`/api/workbench`、`/api/systems`、`/api/people`、`/api/groups`、`/api/projects`、`/api/runner-nodes`、`/api/integrations/*`、`/api/status` 等 — [RequirementChat.tsx:send], [Tasks.tsx:load], [Groups.tsx:save], [Nodes.tsx:save]
- QA API：`/api/features/*`、`/api/cases/*`、`/api/tasks/*`、`/api/batches/*`、`/api/runs/*`、`/api/stats/*`、`/api/systems/{id}/model-config` — [QaFeature.tsx:load], [QaTasks.tsx:load], [QaExecution.tsx:load], [QaSystem.tsx:StatsTab]
- `RequirementChat` 写 `vega.permMode`、`vega.effort`、`vega.dockW`，读 `vega_me`/`vega_user`；注册 Escape、`vega-me-updated` 与分割条拖拽 — [RequirementChat.tsx:localStorage], [RequirementChat.tsx:previewFull]
- `WorkbenchFlow` 动态导入 `@antv/g6` 与 `@antv/g6-extension-react`，注册节点/边，挂 ResizeObserver 与指针事件，卸载销毁图 — [WorkbenchFlow.tsx:registered]
- 登录成功 `login()` 后跳 `/reqs`；多个页面用 `nav()` 做路由跳转 — [Login.tsx:submit]
- `QaReport` 播放器每 900/speed ms 推进帧，灯箱监听 window Escape/方向键 — [QaReport.tsx:Playback], [QaReport.tsx:Lightbox]

## Verification
- Run: `pnpm build`（在 `web/` 下执行）