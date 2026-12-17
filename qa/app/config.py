from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    # 与 Vega 共库：qa_* 表是本服务的，person/dev_group/dev_system/requirement 只读
    database_url: str = "postgresql+asyncpg://qa:qa@localhost:5432/vega"

    # 校验 Vega 的 HMAC token（必须与 Vega 的 VEGA_SECRET_KEY 完全一致）
    vega_secret_key: str = ""

    # 逗号分隔。Vega web 的开发/生产 origin。
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    runner_dir: str = "runner"
    case_timeout_ms: int = 600_000

    # 测试文件库的根目录：API 上传、worker 读取，两者必须挂同一个卷
    assets_dir: str = "assets"

    # 浏览器出口代理：部署信息，客户不该配。按目标主机声明，或给出可选出口
    # （BROWSER_PROXY_OPTIONS 形如 code:名称:代理地址，环境里只存 vpn:code）。
    browser_proxy_routes: str = ""
    browser_proxy_options: str = ""

    # 调试台（playground）：调试容器池由部署侧提供，未配置时相关路由返回 503
    playground_host: str = "127.0.0.1"
    # 容器:端口 列表，例如 "5831:19030,5841:19040"
    playground_pool: str = ""
    playground_slots: int = 10
    playground_max_sessions_per_user: int = 2
    playground_public_host: str = ""
    playground_token: str = ""
    playground_session_prepare_seconds: int = 240

    # 测试文件上传限额
    max_upload_bytes: int = 20 * 1024 * 1024
    max_project_assets_bytes: int = 100 * 1024 * 1024

    # 定时执行的轮询间隔
    scheduler_poll_seconds: int = 20

    # 执行产物清理：后台协程每 24 小时跑一次
    artifact_cleanup_enabled: bool = True
    artifact_retention_days: int = 30
    # 每个任务保留的批次执行记录数：与 task_common.BATCH_KEEP 同源，
    # 否则「界面还留着的批次」产物会被清理协程提前删掉（批次报告就没了）
    artifact_keep_per_task: int = 10

    # worker 心跳超时：超过这个时间没心跳就视为失联，API 的 worker 状态页也用它
    worker_stale_seconds: int = 90

    # 模型健康巡检：默认 30 分钟一次，避免频繁消耗 token
    model_health_enabled: bool = True
    model_health_interval_seconds: int = 1800
    model_health_timeout_seconds: float = 20.0

    # 环境变量密钥。生产必须设置；开发默认值只用于本机联调。
    environment_secret_key: str = "dev-environment-key-change-me"
    # 通知里拼报告链接用；留空则只发相对路径
    public_base_url: str = ""

    # 测试执行通知：与 Vega 集成中心同一个全局 bot。两个服务是独立镜像，
    # 只能各自从环境读（库里的加密 token 仍优先，见 app/notify.py）。
    octo_api_url: str = ""
    octo_bot_token: str = ""

    # 部署触发测试：与 Vega 共享的内部调用密钥（Vega 侧 VEGA_QA_SERVICE_TOKEN）
    qa_service_token: str = ""

    @property
    def runner_path(self) -> Path:
        p = Path(self.runner_dir)
        return p if p.is_absolute() else (BACKEND_DIR / p).resolve()

    @property
    def assets_path(self) -> Path:
        p = Path(self.assets_dir)
        return p if p.is_absolute() else (BACKEND_DIR / p).resolve()


@lru_cache
def get_settings() -> Settings:
    return Settings()