# 系统管理「编辑系统」保存失败提示被弹窗遮挡（2026-12-21）

## 根因

- `web/src/pages/Systems.tsx` 的 `save()` 在保存失败时只调用全局 `toast.error(e.message)`。
- 全局 `Toaster`（`web/src/ui/toast.tsx` → `animated-toast-stack.tsx`）固定层是 `fixed z-[90]`，而 `center-morph-modal.tsx` 的遮罩与面板都是 `z-[100]`，toast 落在模态框与 backdrop 之下（被模糊、遮挡），用户在编辑弹窗内看不到报错。

## 改动

- `web/src/pages/Systems.tsx`：新增 `saveError` 状态；保存失败时改为在编辑/新建系统弹窗内、滚动区下方和底部「保存」按钮上方渲染 `role="alert"` 错误条；重新打开弹窗或再次保存时清空；保存成功仍走原有 `toast.success` 并关闭弹窗。
- 未改动全局 toast 组件与 z-index，其他页面 toast 行为不受影响。
- `web/src/i18n/locales/zh.ts` / `en.ts`：补充 `common.saveFailed` 兜底文案。

## 验证（本地 compose，http://127.0.0.1:8180）

- 使用 `web/Dockerfile` 从本分支源码重建 `vega-web` 镜像并重建 `vega-web-1` 容器。
- 真实浏览器：Playwright Chromium，1440×900，zh-CN，管理员登录态。
- 保存失败场景：在「系统管理」点击第一条系统的「编辑」，点击「保存」时用 Playwright 拦截 `PUT /api/systems/2` 返回 400 `{"detail":"保存失败：仓库路径已存在，请修改后重试"}`，避免修改共享库里的真实系统数据；页面真实走 `api()` 失败分支。

### 修复前（`before.png` / `before.json`）

- `PUT /api/systems/2` → 400。
- 弹窗内无报错节点（`dialogTextHasError: false`，`dialogAlerts: []`）。
- 错误只出现在全局 toast：文本为「保存失败：仓库路径已存在，请修改后重试」，toast 层 `z-index: 90`，模态框 `z-index: 100`；toast 中心点 `elementFromPoint` 命中遮罩 `BUTTON`，不在 toast 内，确认被遮挡。

### 修复后（`after.png` / `after.json`）

- `PUT /api/systems/2` → 400。
- 弹窗内出现 `role="alert"` 错误条，内容「保存失败：仓库路径已存在，请修改后重试」，可见，位于保存按钮上方（rect `x=365, y=730, w=710, h=37.5`），`dialogTextHasError: true`。
- 额外回归：同一页面拦截 `PUT` 返回 200 时，弹窗正常关闭，全局 toast 仍以 `z-index: 90` 显示「已保存」。

## 跑法

```bash
# 需本地 compose 已运行在 127.0.0.1:8180，并准备管理员 token（也可用登录接口获取）
echo '<admin token>' > /tmp/vega_admin_token
node e2e-evidence/system-edit-save-error-2026-12-21/check_save_error.cjs after
```