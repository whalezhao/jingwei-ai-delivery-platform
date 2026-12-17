# 需求对话 document-skills 只读解析实测（2026-12-17）

验证 PR #52（`02cd165`）修复结果：需求对话不再出现 `permission_denied` / `requires approval` / `was blocked` / `max_turns`，模型通过 document-skills + `vega.office_read` 读取原始 docx（含 Word 批注）并引用 PRD 内容。

## 环境

- 地址：http://127.0.0.1:8180/reqs/1
- 需求：`REQ-APP_CISDIGIT-2612-001` 缓存中心监控页面性能优化
- 需求文档：`102.缓存中心_PRD_产品需求说明书_V6.1.docx`（5,290,183 字节，v1 已定稿）
- 部署：本地 Docker Compose 项目 `vega`，镜像代码与 `origin/main` `02cd165` 一致
- 入口：真实浏览器（Playwright Chromium，1440×1100）在页面输入并发送问题

## 本轮实测

- 用户消息（plan_message 23）：
  `请根据 PRD 文档整理本次需求的变更内容，重点说明监控页面新增的 TOP N 规则、命中率加权口径以及整体校验逻辑，并列出 PRD 中的 Word 批注。`
- runner_task：`12`，`plan_turn`，`done`，无错误
- 全新 claude 会话：`dfcccd70-cc2d-40ab-a2d9-9b23bc5b5172`（`resume=false`）
- plan_event 15 条：`raw=5, thinking=3, tool_use=3, tool_result=3, usage=1`
- 工具调用（全部成功，`is_error=false`）：
  1. `Skill {"skill":"docx"}`
  2. `Bash python -m vega.office_read docx /root/vega-runner/docs/req-1/102.缓存中心_PRD_产品需求说明书_V6.1.docx`
  3. `Grep` 在 office_read 的输出文件里检索 PRD 内容
- 报错统计：`permission_denied|requires approval|was blocked|max_turns` 关键字命中 **0** 条
- 备注：本轮模型网关出现过 1 次 `api_retry`（HTTP 504 `server_error`，随后自动重试成功），与权限/工具审批无关；调用链与返回内容均正常。

## 结果核对

模型回答（`answer.md`）引用了原始 docx 的具体内容：

- TOP N 规则：两张趋势图均按访问次数合计降序取前 N 个 Key，N 可选 `10 / 20 / 50 / 100`、默认 `20`，其余合并为“其他”。
- 命中率加权口径：其他曲线按 `Σ未入选Key该点命中次数 / Σ未入选Key该点访问次数` 计算。
- 整体校验逻辑：统计数据增量写入，保留最近 30 天，超过 30 天每日定时物理删除。
- Word 批注：列出 3 条批注（批注人均为 `Cq`，时间 2026-12-02/2026-12-07，内容为“1221新增增加下拉选择取前 N 个缓存Key”等）。

## 截图

| 文件 | 内容 |
|---|---|
| `req-chat-docs-skills-2026-12-17/02-chain-office-read.png` | 调用过程：`Skill docx` 与 `python -m vega.office_read docx ...` 执行完成 |
| `req-chat-docs-skills-2026-12-17/03-answer-prd.png` | 回答：TOP N 规则（10/20/50/100，默认 20）与时间粒度 |
| `req-chat-docs-skills-2026-12-17/04-answer-comments.png` | 回答：加权口径、30 天保留、3 条 Word 批注 |

附带文件：

- `req-chat-docs-skills-2026-12-17/answer.md`：本轮模型回答正文
- `req-chat-docs-skills-2026-12-17/verify_task12.txt`：plan_event 逐条记录与统计
- `req-chat-docs-skills-2026-12-17/capture_chat.cjs`：Playwright 截图脚本

## 复现命令

```bash
docker exec vega-db-1 psql -U vega -d vega -Atc \
  "select id,type,status,error,finished_at,payload::jsonb->>'session_id',payload::jsonb->>'resume' from runner_task where id=12;"
docker exec vega-db-1 psql -U vega -d vega -Atc \
  "select kind,count(*) from plan_event where runner_task_id=12 group by kind order by kind;"
docker exec vega-db-1 psql -U vega -d vega -Atc \
  "select count(*) from plan_event where runner_task_id=12 and payload::text ~* 'permission_denied|requires approval|was blocked|max_turns';"
```
