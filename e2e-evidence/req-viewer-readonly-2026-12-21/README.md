# 已认领需求：非认领人只读可见、仅认领人可对话（2026-12-21）

## 环境

- 后端：`uv run uvicorn vega.main:app --host 127.0.0.1 --port 8180`，临时 SQLite `/tmp/vega-e2e-view.db`，`VEGA_DISABLE_SCHEDULER=1`
- 前端：`pnpm dev --host 127.0.0.1 --port 5173`（`/api` 代理到 8180）
- 数据：`e2e-evidence/req-viewer-readonly-2026-12-21/seed_view_e2e.py` 建组/系统与两个非管理员用户 `owner`（认领人）、`viewer`（非认领人），均 `product+dev`、密码 `pw`；`owner` 认领需求 REQ-VIEW-2612-001，上传第一版定稿文档「需求文档.md」，建方案快照 v1，并分别插入需求/方案两段会话消息
- 浏览器：Playwright chromium headless，三套上下文分别以 `viewer` / `owner` / `admin` 登录打开 `/reqs/1`

## API 层结果（viewer token）

`{"detail": 200, "docs": 200, "plan_messages_req": 200, "plan_messages_plan": 200, "plan_versions": 200, "post_message": 403, "put_req": 403, "delete_doc": 403}`

## 页面层结果（`check_viewer_readonly.cjs`，全部断言通过）

| 角色 | 详情/文档预览/对话 | 发送框 | 只读提示 | 定稿/撤回/删除/反馈 Bug/上传入口 |
|---|---|---|---|---|
| viewer（非认领人） | 可见（方案与需求两段会话消息、定稿文档、方案快照） | 0 个 | 「仅认领人可对话」 | 0 个 |
| owner（认领人） | 可见 | 1 个 | 无 | 可见 |
| admin（管理员） | 可见 | 1 个 | 无 | 可见 |

控件级数字见同目录 `results.json`。

## 截图

- `viewer-plan-session-readonly.png`：非认领人打开方案会话，只读可见、底部提示「仅认领人可对话」、无发送框/上传/定稿按钮
- `viewer-requirement-session-readonly.png`：非认领人切到需求会话，同样只读
- `owner-plan-session-writable.png`：认领人发送框与写按钮正常
- `admin-plan-session-writable.png`：管理员发送框与写按钮正常

## 跑法

```bash
# 在仓库根，先起 8180 api（见上，admin 密码需设为 `adminpass`）与 5173 vite
cd api && VEGA_DATABASE_URL=sqlite+aiosqlite:////tmp/vega-e2e-view.db \
  VEGA_SECRET_KEY=e2e-secret VEGA_ADMIN_PASSWORD=adminpass VEGA_DISABLE_SCHEDULER=1 \
  PYTHONPATH=. uv run python e2e-evidence/req-viewer-readonly-2026-12-21/seed_view_e2e.py
cd e2e-evidence/req-viewer-readonly-2026-12-21 && node check_viewer_readonly.cjs
```
