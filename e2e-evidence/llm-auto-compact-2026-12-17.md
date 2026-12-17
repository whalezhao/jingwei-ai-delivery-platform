# 人员/研发组自动压缩阈值（claude --autocompact）e2e 证据

日期：2026-12-17。环境：本机 docker compose（`/Users/han/github/vega/docker-compose.yml` + 指向 gannet worktree 的临时 override），web/api 入口 `http://127.0.0.1:8180`，数据库为 compose 内 `vega-db-1`。

## 1. 迁移/建列

api 启动时 `init_db` 幂等补列；启动后查表：

```
person     | llm_auto_compact | character varying(16) |
dev_group  | llm_auto_compact | character varying(16) |
```

## 2. 真实触发需求对话并抓 claude argv

给 admin（person 1）PUT `/api/people/1 {"llm_auto_compact":"400000"}`，新建临时需求 REQ-APP_CISDIGIT-2612-002 并 claim，发送一条 plan 对话后，在 runner 容器轮询 `docker top vega-runner-1 -eo pid,args`，抓到实际进程参数（节选）：

```
claude -p --output-format stream-json --verbose --include-partial-messages --effort high --autocompact 400000 --allowedTools ... --session-id ... 需求：REQ-APP_CISDIGIT-2612-002《e2e 自动压缩阈值临时验证》
```

api 侧解析日志与 runner 侧 spawn 日志：

```
vega.llm    claude config: model=deepseek-v4.1-flash-1214 effort=high autocompact=400000 source=person
vega.claude claude spawn: autocompact=400000 effort=high model=deepseek-v4.1-flash-1214
```

## 3. 优先级验证（人员 > 研发组 > 全局默认）

清空人员配置（`llm_auto_compact: ""`）→ 传 `--autocompact auto`（全局默认 `VEGA_CLAUDE_AUTO_COMPACT_TOKENS=auto`）：

```
vega.llm    claude config: model=deepseek-v4.1-flash-1214 effort=high autocompact=default:auto source=person
vega.claude claude spawn: autocompact=auto effort=high model=deepseek-v4.1-flash-1214
```

给研发组 2（基础框架能力中心）PUT `{"llm_auto_compact":"400000"}`、人员留空 → 生效组值：

```
vega.llm    claude config: model=deepseek-v4.1-flash-1214 effort=high autocompact=400000 source=person
vega.claude claude spawn: autocompact=400000 effort=high model=deepseek-v4.1-flash-1214
```

人员配 100000、组仍配 400000 → 人员覆盖组：

```
vega.llm    claude config: model=deepseek-v4.1-flash-1214 effort=high autocompact=100000 source=person
vega.claude claude spawn: autocompact=100000 effort=high model=deepseek-v4.1-flash-1214
```

## 4. API 校验（非法值 400，可读中文报错）

```
PUT /api/people/1 {"llm_auto_compact":"99999"} → 400 自动压缩阈值只能是 auto，或不小于 100000 的整数（tokens），收到 '99999'
PUT /api/people/1 {"llm_auto_compact":"abc"}   → 400 自动压缩阈值只能是 auto，或不小于 100000 的整数（tokens），收到 'abc'
PUT /api/groups/2 {"llm_auto_compact":"99999"} → 400 自动压缩阈值只能是 auto，或不小于 100000 的整数（tokens），收到 '99999'
```

合法值：`"auto"` / `"400000"` / 整数 `200000`（归一化为字符串）；`""` 归一化为 `null`（继承）。

## 5. 前端控件

人员编辑弹窗中的「自动压缩阈值」下拉（留空/auto/100K…1M），超过当前模型登记窗口时显示不拦截提示：

![人员编辑弹窗自动压缩阈值](llm-auto-compact-people.png)

`GET /api/llm/options` 返回（供前端窗口提示）：

```json
{"default_model":"qwen4-35b-a3b","default_context_window":262144,"context_windows":{"qwen4-35b-a3b":262144,"qwen3.8-flash-next":262144,"deepseek-v4.1-flash":1048576}}
```

## 6. 环境与清理

- runner 镜像内 `claude --version` → `2.1.351 (Claude Code)`；`--help` 中 `--autocompact <auto|tokens> (auto, or at least 100k tokens)`、`--effort` 均在。
- e2e 使用的临时需求、消息、任务及配置均已清理/恢复为空；人员 1 与研发组 2 的 `llm_auto_compact` 已恢复 NULL。
- 本地容器已用 gannet 代码重建并 `up -d`（api/runner/web），替代了此前指向 burrfish 的同名容器。
