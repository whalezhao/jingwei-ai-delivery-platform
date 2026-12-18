# 个人设置 LLM「连接测试」e2e 证据

日期：2026-12-18。环境：本机 docker compose（项目 `vega`，`/Users/han/github/vega/docker-compose.yml` + 指向本 worktree `/Users/han/orca/workspaces/vega/dace` 的临时 override 重建 api/web 镜像），web/api 入口 `http://127.0.0.1:8180`，数据库为 compose 内 `vega-db-1`。浏览器为真实 Chrome（agent-browser），以 admin（person 1，已保存阿里云自定义上游配置与 key）登录。

## 1. 成功（已保存配置，表单留空回落）

打开「个人设置」→ 个人 LLM 配置区点「连接测试」，请求 `POST /api/llm/test` 返回 200：

```
连接成功（1293 ms，模型 deepseek-v4.1-flash-1214）
```

![success](llm-connection-test-2026-12-18/success.png)

api 容器日志：

```
WARNING vega.llm 自定义上游模型 'deepseek-v4.1-flash-1214' 未在部署登记，按原样透传
INFO:     172.18.0.4:57852 - "POST /api/llm/test HTTP/1.1" 200 OK
```

## 2. 失败：表单填错 API Key

在「LLM API Key」输入一个无效 key 后点「连接测试」，显示红色错误摘要（不回显 key）：

```
连接失败：上游返回 HTTP 401：{"request_id": "ae12c3b4-3e96-9cb8-a2be-eefe2497e19b", "code": "InvalidApiKey", "message": "Invalid API-key provided. For details, see: https://www.alibabacloud.com/help/en/model-studio/error-code#apikey-error"}
```

![fail wrong key](llm-connection-test-2026-12-18/fail-wrong-key.png)

## 3. 失败：Base URL 不可达（Key 留空沿用已保存 key）

把「LLM Base URL」改为 `http://127.0.0.1:9/v1`（API Key 留空，后端回落已保存 key）后点「连接测试」：

```
连接失败：上游返回 HTTP 502：Upstream request failed
```

![fail bad url](llm-connection-test-2026-12-18/fail-bad-url.png)

## 4. 未写库校验

两次失败测试后（未点保存），直接查库确认 admin 配置未被改动：

```
https://ws-yv3guix7yld8cgdu.ap-southeast-1.maas.aliyuncs.com/apps/anthropic|deepseek-v4.1-flash-1214|t|t
```

（base_url | model | has_llm_key | has_am_key，与测试前一致。）

## 5. 自动化校验

- `cd api && uv run pytest -q`：357 passed（含新增 `tests/test_llm_test.py` 7 条：未登录 401、已保存配置回落与表单覆盖不落库、平台端点未登记模型拒绝且不发起网络、非法 base_url、上游 401 错误摘要且不回显 key、网络失败结构化、已保存 key 无法解密）。
- `cd web && pnpm build`：`tsc -b && vite build` 通过。
