# 需求文档 docx 渲染修复实测（2026-12-18）

修复需求对话右侧文档预览的 docx 渲染：`mammoth` 转语义 HTML 只保留段落/表格结构、丢失 Word 版式（封面、页边距、页眉页脚、图片宽度），长文档铺成无样式堆叠表格；换用纯前端 `docx-preview` 保留页面排版，markdown（`react-markdown` + `remark-gfm`）与纯文本路径保持不变。

## 环境

- 地址：`http://127.0.0.1:8181/reqs/1`（分支 `feature/fix-docx-document-renderer` 的 `pnpm build` 产物 + 同 `deploy/nginx.conf` 临时 nginx 容器，接入本地 compose `vega_default` 网络复用 `vega-api-1`；合并后改在 `8180` 复验）
- 需求：`REQ-APP_CISDIGIT-2612-001` 缓存中心监控页面性能优化
- 需求文档：`102.缓存中心_PRD_产品需求说明书_V6.1.docx`（5,290,183 字节，v1），同需求另有 `.md` v2 文档
- 浏览器：Playwright Chromium（headless，1440×900），登录 token 写入 localStorage `vega_token`
- 脚本：`e2e-evidence/fix-docx-document-renderer-2026-12-18/capture.cjs`（`BASE` 指定地址）

## 修复前后对比

| 指标 | 修复前（mammoth，`8180`） | 修复后（docx-preview，`8181`） |
|---|---|---|
| 预览 DOM | `dangerouslySetInnerHTML` 3,183,780 字符的语义 HTML，无样式堆叠 | docx-preview 生成 9 个 `section.docx`，页宽 794px，保留封面/页眉页脚/页边距 |
| 图片 | 21 张中 2 张 broken | 22 张，broken 0 |
| 窄栏（默认停靠栏） | `.rc-preview-body` 宽 398、高 212，横向可滚；封面与表格错乱 | 宿主宽 370，自动 `zoom=0.466` 等比缩放，`scrollWidth=398` 与容器同宽无横向溢出，`scrollHeight=13814` |
| 表格与图表 | 表格单元格挤成细列，版式丢失 | 修订/审批/目录等表格灰底表头、列宽、边框与 Word 一致；内嵌流程图/截图正常显示 |
| 全屏预览 | — | 容器宽 1406 时 `zoom=1`、页宽 794 居中；层级已修，真正盖住顶栏与侧栏 |
| Markdown 文档 | 正常 | 仍走 `react-markdown`（标题 `需求文档：缓存中心监控页面性能优化`，正文 6,988 字） |

实现要点：`DocxRenderer` 懒加载 `docx-preview`（独立 chunk 176.70 kB / gzip 52.14 kB），以 `ignoreWidth:false, ignoreHeight:true, breakPages:false` 连续排版，`ResizeObserver` 按容器宽度算 `zoom`；加载/失败/空文档与卸载清理由组件自身处理。`DocPreview` 改为按扩展名分派，未识别格式提示下载，后续可在 `PREVIEW_KIND` 注册 `pptx`/`pdf` 渲染器。`mammoth` 已从 `web/package.json` 移除。顺带修复 `.rc-dock`（`position: sticky`）形成 stacking context 导致全屏预览被 `z-40` 顶栏压住的问题（`global.css` 中 `:has(.rc-preview.full)` 抬升 dock 层级）。

## 截图

| 文件 | 内容 |
|---|---|
| `fix-docx-document-renderer-2026-12-18/00-before-dock.png` | 修复前：mammoth 渲染的 docx，封面与表格无样式错乱 |
| `fix-docx-document-renderer-2026-12-18/01-dock-cover.png` | 修复后：默认停靠栏，封面（标题/版本/五矿 logo）等比完整显示 |
| `fix-docx-document-renderer-2026-12-18/02-dock-scrolled.png` | 修复后：停靠栏滚动到列表/标题正文，层级与缩进正常 |
| `fix-docx-document-renderer-2026-12-18/03-fullscreen-cover.png` | 修复后：全屏预览（`zoom=1`），盖住顶栏侧栏，封面原尺寸 |
| `fix-docx-document-renderer-2026-12-18/04-fullscreen-tables.png` | 修复后：全屏预览滚到修订/审批表与目录，表格版式与 Word 一致 |
| `fix-docx-document-renderer-2026-12-18/05-md-unchanged.png` | 回归：切换同需求 `.md` 文档，仍由 react-markdown 渲染 |

## 观测与说明

- 页面无 `pageerror`；唯一 404 为既有 `GET /api/requirements/1/tests?limit=3`（测试卡接口，本次未改动）。
- 默认停靠栏宽度约 398px，按页宽等比缩放到 0.47 倍，适合看整体版式；阅读正文建议点右上角全屏（或拖宽文档栏），此时页面按 794px 原尺寸居中渲染。
- 构建：`cd web && pnpm build` 通过（`DocxRenderer` 独立懒加载 chunk）；`cd api && uv run pytest -q` 通过（本次未改 api）。
- 复现：`BASE=http://127.0.0.1:8181 node e2e-evidence/fix-docx-document-renderer-2026-12-18/capture.cjs`
