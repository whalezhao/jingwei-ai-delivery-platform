# 需求对话 CRG 检索修复 e2e 证据（req 1）

环境：本机 kiri Docker，compose 项目 `vega`，仅用当前 worktree 镜像重建 `api`、`runner`（未重启 web/qa/playground-1，未动 aster-qa）。需求 1「缓存中心监控页面性能优化」关联主仓 `app-cisdigital-cap-cache-center` 与关联仓 `fe-cisdigital-cap-cache-center`。

## 结论

- `plan_timing`：task 14 / 15 均为 `mcp_transport=http`、`crg_warm=ready`（不再回退 stdio）。
- task 14（只读搜索实现）：无 Grep / Read / Glob，全部走 CRG：
  - `mcp__code-review-graph__semantic_search_nodes_tool` ×3，`search_mode=hybrid`，app 仓返回 45+ 命中、fe 仓 45+ 命中、TOP N 查询 30+ 命中。
  - `mcp__code-review-graph__query_graph_tool` ×3（`callees_of` 17/25 个调用点命中，`callers_of` 0）。
  - 最终回答明确写明主仓与关联仓 `repo_root` 两仓各自检索，并给出接口/类/方法表格。
- task 15（改动影响面评估）：
  - `mcp__code-review-graph__get_impact_radius_tool` ×2，app 仓 `status=ok`（changed 7 files / impacted 1 file，`head_matches_build=true`），fe 仓 `status=ok`（changed 5 / impacted 1，`head_matches_build=true`）。
  - `mcp__code-review-graph__query_graph_tool` ×3（`callers_of` app 命中 1 个调用点）。
  - 之后才用 Read/Glob/Grep 核对源码行号（不是静默降级；CRG 先调用且命中）。

## 截图

| 场景 | 截图 |
|---|---|
| task 14 提问 + `semantic_search_nodes_tool` ×2 / `query_graph_tool` ×3 过程 | ![semantic 过程](./req1-crg-search-2026-12-17/req1-semantic-dialogue.png) |
| task 14 回答：引用 `code-review-graph` 与两仓 `repo_root` | ![semantic 回答](./req1-crg-search-2026-12-17/req1-semantic-answer.png) |
| task 15 提问 + `get_impact_radius_tool` ×2 / `query_graph_tool` ×3 过程 | ![影响面过程](./req1-crg-search-2026-12-17/req1-plan-question.png) |

## plan_event 原始与整理证据

- 原始事件：`e2e-evidence/req1-crg-search-2026-12-17/plan_event_14_15.jsonl`（`runner_task_id in (14,15)`，共 68 行）。
- 结构化摘录：`e2e-evidence/req1-crg-search-2026-12-17/tool_evidence.json`（tool_use 参数与 tool_result 的 status/search_mode/summary/影响面计数按 tool_use_id 对齐）。
- runner 日志摘录：`e2e-evidence/req1-crg-search-2026-12-17/runner_crg_e2e.log`。

复现查询：

```sql
select runner_task_id, id, kind, payload
from plan_event
where runner_task_id in (14, 15)
order by runner_task_id, id;
```

关键 plan_event 证据行：

- 1419 / 1420 / 1432 `tool_use`：`mcp__code-review-graph__semantic_search_nodes_tool`；1421 / 1422 / 1434 `tool_result`：`status=ok`, `search_mode=hybrid`。
- 1426 / 1428 / 1430 `tool_use`：`mcp__code-review-graph__query_graph_tool`；1427 / 1429 / 1431 `tool_result`：`status=ok`（1427/1431 命中 17 / 25 个调用点）。
- 1443 / 1445 `tool_use`：`mcp__code-review-graph__get_impact_radius_tool`；1444 / 1446 `tool_result`：`status=ok`, `changed_file_count` 7 / 5, `impacted_file_count` 1 / 1。
- 最终回答：`plan_message` id 28（task 14）与 id 30（task 15），两者正文均标注 CRG `repo_root` 两仓检索。

## 复现 grep 根因与修复对照

- 修复前 task 13（10:37 UTC 会话请求 shape 仍为旧系统提示）`tool_use` 只有 Read/Grep/Glob；`plan_timing` 为 `mcp_transport=stdio`、`crg_warm=starting`。
- 根因一：`api/vega/routers/requirements.py` 的 `_PLAN_RULE` / `_DOC_RULE` 明文要求 `查看文件与仓库只用 Read/Grep/Glob/LS/LSP/code-graph`、`不要尝试 MCP`，覆盖了系统提示；同时 `_DIALOG_TOOLS_PROMPT` 对 code-review-graph 只有泛泛提及。
- 根因二：`runner.py` 的 `_crg_embed` 无 `--wait`、batch 默认 100 个节点（约 4s/条 >> CRG HTTP 120s 超时）、`_crg_sync_bg` 每轮重复起 embed（被锁跳过 `Skipped: Another code-review-graph write is already running`）；`_crg_ready` 失败静默。
- 根因三：CRG HTTP 冷启上限 15s 对 20MB graph 太短，容器负载下超时回退 stdio；多仓 prompt 只给路径，未要求传 `repo_root`。

修复后验证：

- `api` 全量测试：`cd api && uv run pytest -q` → **323 passed**。
- `runner`/`api` 重建后，runner 内 CRG HTTP server（`serve --http --repo ...`）为 ready；task 14/15 `mcp_transport=http`, `crg_warm=ready`。
- 经 task 13 触发的后台 `embed --wait` 进程（app / fe 各一个，`CRG_OPENAI_BATCH_SIZE=4`）在持续写入向量：`embeddings` 表 app 从 100 增长到 292、fe 从 71 增长到 263（19:44 CST 时点），无锁冲突/超时告警；全量基线向量索引仍在后台继续补齐（app 共 1378 非 File 节点、fe 共 1064 非 File 节点）。
- 为缩短 e2e 等待，已定向 seed 了监控相关节点（app 36 节点、fe 7 节点）到 `embeddings` 表，task 14 `semantic_search_nodes_tool` 的 `search_mode=hybrid` 命中即包含这些节点及后台已嵌入节点。

## 关键提示词改动

- `api/vega/claude.py`：`_DIALOG_TOOLS_PROMPT = _CRG_PROMPT + ...`，默认模式与 plan 模式均带 CRG 工具名（`semantic_search_nodes_tool` / `query_graph_tool` / `get_impact_radius_tool` / `get_minimal_context_tool`）、多仓 `repo_root` 要求和降级说明；`_CRG_PROMPT` 由泛泛「code-graph」改为明确工具名与顺序。
- `api/vega/routers/requirements.py`：新增共享 `_CRG_RULE`，拼入 `_PLAN_RULE` 与 `_DOC_RULE`；删除「不要尝试 MCP」「只用 Read/Grep/Glob/LS/LSP」等覆盖性措辞，改为明确禁止静默退回关键字搜索、CRG 不可用时才降级并说明原因。
- `api/vega/config.py`：新增 `crg_embedding_batch_size: int = 4`；`runner.py` `_crg_env` 注入 `CRG_OPENAI_BATCH_SIZE`。
- `api/vega/runner.py`：embed 加 `--wait`、超时 6h、成功/失败日志与耗时；`_crg_embed_bg` 按 repo 单飞去重；`_crg_ready` 无图/降级 warning；`_exec_plan_turn` 在回退 stdio 时 warning（含 repo/state）；多仓 prompt 追加 `repo_root` 说明。
- `api/vega/crg_http.py`：`READY_TIMEOUT = 45.0`。
