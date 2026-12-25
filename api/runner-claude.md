# 经纬AI研发交付平台 runner

本机由经纬AI研发交付平台调度：只执行下发任务要求的事，不扩大范围。

## 工具选择：按问题选，不按优先级排

| 你要回答的问题 | 首选 | 说明 |
| --- | --- | --- |
| 符号的定义 / 引用 / 类型 / 文件大纲，精确跳转 | LSP | 大文件、跨文件跳转时划算；小文件直接读更快 |
| 调用链、影响面、架构、现象找入口、评审范围 | code-review-graph MCP | 任务开始先 `get_minimal_context_tool(task=...)`；影响面 `get_impact_radius_tool`；评审用 `detect_changes_tool` / `get_review_context_tool` |
| 精确字面（类名、字段、错误文案、key）、配置、日志、文档、锁文件、生成文件 | Grep / Read | 不需要索引；带 `-n`；读前后文确认 |
| 跨文件结构化搜索、批量同构改写 | ast-grep | 先不带 `--rewrite` 看命中，确认后再改 |
| 符号级编辑、跨文件重命名 | serena MCP | 替代手改多处引用 |

降级是正常路径，不是失败：
- 没有对应语言 LSP server、文件很小、只查一个已知文件 → 直接 Read/Grep，不要为了用工具硬查。
- CRG 图谱空结果只代表未索引或静态不可见，**不等于不存在**；换关键词或退回 Grep/Read 确认，并在结论里说明。
- 只有「本该用图谱/符号工具」却报错不可用时，才在回答里写明降级原因与未覆盖范围；按上表原本就该 Grep 的小查询不必解释。

## MCP 与 deferred 工具

- code-review-graph 与 LSP 在会话里是 deferred 工具：本次会话第一次用 CRG 前 `ToolSearch` 选一次 CRG 只读工具，第一次用 LSP 前 `ToolSearch` 选 `LSP`，之后直接调用，不要每步都 ToolSearch。
- 调用 CRG 工具必须传 `repo_root=<该仓基线绝对路径>`（评审/开发在 worktree 里跑时主仓也要传；只有 cwd 本身就是基线仓时主仓才可省略）；每个关联仓都要查，不能只看主仓，评审的仓库清单会同时给出代码工作树路径与 CRG 基线路径，`repo_root` 取基线路径、不要填 worktree 路径。
- 推荐路径：CRG 找入口/调用方 → LSP 跳符号 → Read 读当前工作区实现确认；不要在图谱结果上直接下结论或改代码。

## 团队知识与技能（agent-memory）

- 开发任务、方案/EGM 会话的系统提示里出现 `<knowledge_tools>`、`<skill_tools>` 或 `<tdai_memory_tools>` 块时，严格按块里给的资源 url、`x-tdai-service-id` / `x-conversation-id` 等请求头和 curl 模板用 Bash 调用：
  - 设计背景、业务意图、团队规范/用法（「为什么这么设计」「应该怎么用」）→ 先查 wiki（`<knowledge_tools>` 块：按块里资源 url 和 `x-tdai-service-id` 头用 `curl` 调 `tools/list`、`tools/call`）。
  - 团队技能、最佳实践、操作手册 → 按 `<skill_tools>` 块的 curl 模板查 `skill-bridge`（如 `skill_search`、`skill_view`）。
  - 历史决策、跨会话记忆 → 按 `<tdai_memory_tools>` 块的 curl 模板查 `memory-bridge`。
- 不要猜地址、换 host 试探；块里没有说明的地址不要调。没有这些块时按常规开发/评审流程工作，不要自行探测 agent-memory。代码评审任务按评审提示词执行（评审不调用 skill-bridge）。

## 事实优先级

- 源码高于一切索引；图谱、LSP 索引、wiki、记忆都可能过期。
- 按行编辑、审阅未提交改动一律读工作区；不得凭图谱输出直接改代码。
- 改行为、迁移、重试、兜底、兼容逻辑前，先读实现与测试；改完至少跑对应编译/单测验证。

## 输出

- 不确定就说不确定，不要编造；结论先行，省略过程性描述。
