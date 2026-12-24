# UI 应用层组件（ui）

## Overview

vega Web 端的应用层组件集合：对 `web/src/components/motion`（beUI 源码组件）做业务化包装，
提供表格、表单外壳、选择器、提示与页面骨架。全部为无路由、无数据请求的受控组件或模块级
单例服务；页面通过相对路径直接引入（无 barrel 导出），例如
`import DataTable from "./ui/DataTable"`（见 `../App.tsx:81-83` 的引入方式）。

## Interface

- `DataTable`（默认导出）：泛型表格，`DataTableProps<T>` 含 `rowKey`、`dataSource`、
  `columns: DataTableColumn<T>[]`、`loading`、`onRowClick`、`emptyText`、`rowHeight`、
  `defaultPageSize`、`pageSizeOptions`、`className`、`serverPagination`
  [`DataTable.tsx:19-66`]。
- `Chain`、`FileChip`、`SourceChips`，类型 `ChainItem`、`ChainStatus`（`loading|success|error|abort`）
  [`Chain.tsx:8-37`, `Chain.tsx:84-115`]。
- `SearchSelect`（默认导出）：可搜索单选，值类型 `string | number | null | undefined`，
  支持 `clearable`、`disabled`、`onOpen`、`leftIcon` [`SearchSelect.tsx:20-48`]。
- `FilterSelect`（默认导出）：顶栏全局筛选，值类型 `number | null`，必带 `placeholder`、`allLabel`
  [`FilterSelect.tsx:11-28`]。
- `confirm(opts)` 与 `ConfirmHost`：Promise 化确认框，`ConfirmOptions` 含
  `title/description/confirmText/cancelText/danger` [`confirm.tsx:9-36`]。
- `useForm(initial)` 与 `Field`（字段外壳）[`form.tsx:9-75`]。
- `toast`（`success/error/info/warning/dismiss`）与 `Toaster` [`toast.tsx:40-67`]。
- `TagInput`（默认导出）：自由标签输入，值 `string[]` [`TagInput.tsx:7-27`]。
- `CopyText`（默认导出）：只读等宽文本 + 复制按钮 [`CopyText.tsx:7-25`]。
- `Badge`（默认导出）与 `BadgeTone`（`neutral|success|warning|danger|info|violet`）
  [`Badge.tsx:4-30`]。
- `Textarea`（默认导出）：带 label/error 的受控多行输入，`onChange(value: string)`
  [`Textarea.tsx:4-22`]。
- `Page`（默认导出）：页面骨架 `title/desc/actions/headerClassName/className/children`；`className` 追加到 section，用于让页面在壳层滚动区里 `flex-1` 撑满高度 [`Page.tsx:4-14`]。
- `MiniTable`（默认导出）：无分页小表，列类型复用 beUI `TableColumn<T>` [`MiniTable.tsx:5-17`]。
- `EffortSelect`（默认导出）：LLM effort 固定选项（`""|low|medium|high|xhigh|max`）
  [`EffortSelect.tsx:5-22`]。

## Invariants

- `DataTable` 本地分页时，`page > totalPages` 会被自动夹回末页；传 `serverPagination` 后
  不再本地切页并隐藏「每页条数」，翻页回调完全交给调用方
  [`DataTable.tsx:114-121`, `DataTable.tsx:205-251`]。
- `DataTable` 用对象引用建行号索引 `indexOf`，`dataSource` 中的行对象必须互不相同，
  否则 `render` 收到的 `index` 会失真 [`DataTable.tsx:141-145`]。
- `DataTable` 表格高度由容器顶部到视口底部的距离动态计算，最小 260px；不是固定 `rowHeight` 撑开
  [`DataTable.tsx:123-131`]。
- `SearchSelect` 用哨兵值 `"__clear__"` 表达清空，选项的真实值不得等于该字符串；
  对外始终回传原始 `number/string`，不会被转成字符串 [`SearchSelect.tsx:17-58`]。
- `FilterSelect` 用哨兵值 `"__all__"` 表达「全部」，选项值必须是 `number`，对外 `null` = 全部
  [`FilterSelect.tsx:11`, `FilterSelect.tsx:33-34`]。
- `confirm` 是模块级单例：同一时刻只保留一个待决对话框，重复调用会覆盖前一个且其 Promise
  不会落定；必须且只需挂载一次 `<ConfirmHost/>` [`confirm.tsx:17-28`]。
- `toast` 状态以不可变数组替换并经由 `useSyncExternalStore` 订阅，故不能在原数组上原地修改；
  `<Toaster/>` 全局挂载一次 [`toast.tsx:12-25`, `toast.tsx:52-59`]。
- `useForm.validate` 只处理 `required`，非必填规则被忽略；`set` 会清掉该字段的既有错误
  [`form.tsx:13-36`]。
- `TagInput` 按中英文逗号拆分并去重，退格仅在草稿为空时删除最后一枚标签；失焦时提交草稿
  [`TagInput.tsx:19-36`, `TagInput.tsx:57`]。
- `Chain` 的节点只有在 `collapsible` 且 `content != null` 时可展开，`expandedKeys` 为受控状态；
  `status` 优先于自定义 `icon` [`Chain.tsx:40-50`]。
- `Chain` 的样式类（`tc-chain*`、`rc-fchip*`、`rc-srcchip*`）定义在全局样式 `../global.css`
  （作用域如 `.td-lane .tc-chain`），不在此目录内 [`Chain.tsx:39-129`]。
- `MiniTable` 高度随行数收敛：`44 + rowHeight * min(max(len, 1), 10)`，超过 10 行不再增高
  [`MiniTable.tsx:28`]。
- `EffortSelect` 把 `null/undefined` 归一为 `""`（沿用全局默认），`onChange` 永远给出字符串
  [`EffortSelect.tsx:24-27`]。

## Side Effects

- `DataTable` 监听 `window` 的 `resize` 并在卸载时移除；悬停截断单元格时渲染 `fixed` 定位的
  `role="tooltip"` 浮层 [`DataTable.tsx:123-131`, `DataTable.tsx:254-266`]。
- `confirm` 通过模块级 `listeners` 集合广播状态；关闭/遮罩点击以 `false` 落定 [`confirm.tsx:20-28`]。
- `toast` 用 `window.setTimeout` 管理自动消失定时器，`dismiss` 清理对应定时器
  [`toast.tsx:19-37`]。
- `CopyText` 调用 `navigator.clipboard.writeText`；被拒绝时静默失败、不显示成功态，
  成功态由 1500ms 定时器复位 [`CopyText.tsx:17-25`]。
- `Textarea`、`TagInput` 等为纯受控组件，无网络或存储访问。

## Verification

- Run: `cd web && pnpm build && pnpm test && pnpm lint && pnpm format:check`
