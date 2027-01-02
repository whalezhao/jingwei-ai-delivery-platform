"""经纬AI研发交付平台全局配置（环境变量前缀 VEGA_，见 pydantic-settings）。"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="VEGA_", env_file=".env", extra="ignore")

    # dev 默认 SQLite；部署到服务器时切 postgresql+asyncpg://…
    database_url: str = "sqlite+aiosqlite:///./vega.db"

    # Fernet 密钥与登录 token 签名都从它派生，部署时必须换
    secret_key: str = "dev-secret-change-me"

    # 平台管理员（首次启动自动建 person.is_admin=True）
    admin_username: str = "admin"
    admin_password: str = "vega"

    # agent-memory proxy（所有 LLM 流量的统一出口）
    am_base_url: str = "http://127.0.0.1:8096"
    # agent-memory hub（面板/管理 API：团队与专家列表）
    am_hub_base_url: str = "http://127.0.0.1:8125"
    # agent-memory 知识服务（Wiki / CodeGraph）：proxy 注入的 <knowledge_tools>
    # 让模型 curl {base}/v3/tools/*；plan 白名单按此地址放行（服务端只读）。
    # 必须与 AM 侧 KNOWLEDGE_PUBLIC_BASE_URL 同址（不含 /v3）。
    am_knowledge_base_url: str = "http://127.0.0.1:8424"
    am_space_id: str = "default"
    am_user_key: str = ""  # 平台公共业务用户 user_key（sk-mem-…），人员未绑定 am_user_key 时兜底
    # 兜底层模型（person/group 均未配置时）：am proxy 不映射 claude 原生模型名，
    # 必须显式给它能认的名字，否则 404 model not found
    am_default_model: str = "qwen4-35b-a3b"
    # 兜底思考等级：空 = 不传 --effort，让各模型用自己的默认思考强度
    am_default_effort: str = ""
    # 输出上限单独压到 32k：claude 默认 max_tokens 128000，会和输入抢上下文
    claude_max_output_tokens: int = 32000
    # 各模型原生上下文窗口：CLI 靠它算用量、决定何时压缩。声明大于真实窗口
    # 会等撞到上游 400 才发现；未登记的模型落到 claude_max_context_tokens 兜底。
    claude_model_context_windows: dict[str, int] = {
        "qwen4-35b-a3b": 262_144,          # 256K
        "qwen3.8-flash-next": 262_144,     # 256K
        "deepseek-v4.1-flash": 1_048_576,  # 1M
    }
    claude_max_context_tokens: int = 262_144
    # 自动压缩交给 CLI：auto = 按模型真实窗口自行决定；也可填具体 token 数（>=100k）
    claude_auto_compact_tokens: str = "auto"
    # 对话轮只带白名单里真正用得上的 code-review-graph MCP（--strict-mcp-config），
    # 跳过 serena 等未授权 server 的启动开销；置 0 退回全量 MCP（回滚开关）
    plan_strict_mcp: bool = True
    # 对话轮用 runner 常驻的 CRG HTTP server（省每轮 stdio 冷启动 ~5s）；
    # 起不来时自动回退 stdio。置 0 完全走 stdio（回滚开关）
    plan_crg_http: bool = True
    # 常驻基线仓库的 fetch 复用窗口（秒）：TTL 内重复提问跳过 fetch+checkout。
    # 只影响只读问答的基线，开发任务照旧每次同步；0 = 每轮都同步（回滚开关）。
    # 120s 的代价是基线最多滞后两分钟，换来连续追问每轮省一次 fetch
    plan_repo_fetch_ttl: int = 120

    # octo bot API。地址与 token 都只走 .env（VEGA_OCTO_API_URL / VEGA_OCTO_BOT_TOKEN），
    # 仓库里不留内部服务域名；任一为空则通知全部记 notify_log 不外发。
    octo_api_url: str = ""
    octo_bot_token: str = ""  # 兜底：集成中心录入的全局 token 优先

    # 部署触发测试：QA 服务地址 + 内部调用密钥（与 qa-api 的 VEGA_QA_SERVICE_TOKEN 一致）
    qa_base_url: str = "http://qa-api:8000"
    qa_service_token: str = ""

    # 跨域白名单（逗号分隔）：默认 "*"（内部工具；同 nginx 部署时允许携带 cookie）。
    # 填具体来源（如 https://vega.example.com,https://admin.example.com）即收紧并允许 credentials。
    cors_origins: str = "*"

    # claude CLI（测试时指向 stub）
    claude_bin: str = "claude"
    # EGM 插件目录（镜像里 COPY vendor/egm /opt/egm）：只随 EGM 任务用 --plugin-dir 加载，
    # 普通开发/初审会话看不到这七个技能，既不占上下文也不会被误触发
    egm_plugin_dir: str = "/opt/egm"
    # EGM 自动化开关：采用方案版本即自动发起 Goldfish 评审；每周自动跑设计-代码漂移。
    # 部署时可用 VEGA_EGM_AUTO_REVIEW=0 / VEGA_EGM_AUTO_DRIFT=0 关闭
    egm_auto_review: bool = True
    egm_auto_drift: bool = True
    # CI 失败告警去噪：环境/流程类失败不调 LLM、不发群消息；false = 发一条无分析提示便于排查
    ci_noise_silent: bool = True
    # MR 评审返工只认本轮引入的问题：开启后仅 introduced_by_mr 非 false 且高/中优先级触发返工；
    # =0 回退旧行为（modify 即触发，findings 带整篇评审摘要）
    rework_only_introduced: bool = True

    # runner 进程自身
    runner_name: str = ""
    runner_home: str = ""  # 空 = ~/vega-runner；测试/部署可指到别的目录
    # 项目常驻仓库统一根目录（空 = ~/vega-workspace）；worktree/docs 仍在 runner_home
    workspace_home: str = ""
    # CRG 向量：自建 OpenAI 兼容嵌入服务（llama-server，qwen3-embedding 原生 1024 维，不校验模型名）
    crg_embedding_base_url: str = "http://127.0.0.1:18083/v1"
    crg_embedding_model: str = "qwen3-embedding-0.6b-q8_0.gguf"
    crg_embedding_api_key: str = "local"  # 服务不鉴权，CRG 只要求非空
    # 嵌入服务单条约 4s、CRG HTTP 超时 120s：每批节点少一点，避免一批请求超时后整段重试
    crg_embedding_batch_size: int = 4
    api_url: str = "http://127.0.0.1:8181"
    runner_token: str = ""  # 由管理员在界面创建节点后发放

    # ---- 微调预览（Fine-tune Preview）----
    # Preview Gateway 对外端口段：每活跃预览占一个独立端口 = 独立 origin
    preview_port_start: int = 18200
    preview_port_end: int = 18299
    # Gateway 进程内监听刷新间隔（秒）：轮询 DB 中 running 的预览并起停端口监听
    preview_gateway_poll_s: float = 2.0
    # API 访问 Gateway 的地址（容器网络用 http://preview-gateway:{port}；测试可指向本地）
    preview_gateway_host: str = "preview-gateway"
    # Gateway 反代到 runner 的容器主机名（compose 服务名 runner；测试可用 127.0.0.1）
    preview_runner_host: str = "runner"
    # 浏览器访问预览用主机名（空 = 取 API 请求的 Host / 前端主动传）
    preview_public_host: str = ""
    # 预览页面 postMessage 的 Vega web origin（空 = 取请求 Origin / 默认本机 8180）
    preview_web_origin: str = ""
    # 预览 token 有效期（秒）
    preview_token_ttl_s: int = 12 * 3600
    # 预览空闲自动停止（分钟）
    preview_idle_minutes: int = 15
    # 每 runner 并发预览进程上限（默认 3）
    preview_max_concurrent: int = 3
    # 预览依赖安装超时（秒）；超时后落 failed + 可读 error，日志尾部留在 log_tail
    preview_install_timeout_s: int = 300
    # 预览 starting 总超时（秒）：兜底清扫卡死的启动任务，避免 UI 永久停在 starting
    preview_starting_timeout_s: int = 600


@lru_cache
def get_settings() -> Settings:
    return Settings()


def context_window_for(model: str | None = None) -> int:
    """按模型名返回真实上下文窗口；未登记的模型用兜底窗口。"""
    s = get_settings()
    if model:
        window = s.claude_model_context_windows.get(model)
        if window:
            return window
    return s.claude_max_context_tokens
