from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BLANK_", env_file=".env", extra="ignore")

    app_name: str = "blank-ai-workbench"
    database_url: str = "sqlite+aiosqlite:///./data/blank_dev.db"
    redis_url: str = "redis://localhost:6379/0"
    # 网页开发态（localhost:3000）+ 桌面壳（自定义协议 app://bundle）。
    # 桌面壳是独立来源，不放行的话渲染进程直连本机后端会被 CORS 拦掉。
    cors_origins: list[str] = ["http://localhost:3000", "app://bundle"]
    # 空字符串 = 本机单用户模式，不校验 token
    api_token: str = ""
    # 默认不把宿主机绝对路径返回给前端
    expose_workspace_paths: bool = False
    # Fernet 主密钥（urlsafe base64）。留空则自动写入 data/.blank_secret.key
    secret_key: str = ""
    # 主密钥落盘位置。桌面壳会指到用户数据目录（与数据库同一处），
    # 避免升级换包后主密钥跟着换、已存的供应商 Key 全部解不开。
    secret_key_file: str = ""
    # 产物预览页面缓存（PDF/缩略图）。相对路径以 services/api 为基准。
    # 缓存与用户原始产物分离；清理缓存绝不删除工作区文件。
    preview_cache_dir: str = "./data/preview-cache"
    # 运行时设置（含安全与权限）落盘位置。同理：留在包内会在升级后重置成默认值，
    # 客户配好的权限边界会悄悄漂回默认——对"权限可控"来说是致命的。
    settings_file: str = ""
    model_timeout_seconds: float = 60.0
    # 每 IP 每分钟的 HTTP 请求上限。默认 600：桌面版所有窗口共用 127.0.0.1，
    # 一页首屏十来个请求、任务事件 SSE 失败后还会退化成 1.5s 轮询，120 会被正常
    # 使用打满，用户看到的是「连 health 都 429」。600（10/s）既能挡住暴力脚本，
    # 又不会误伤自己；健康检查与 OPTIONS 预检已在中间件里直接放行。
    # 0 或负数 = 关掉限流，只该在受控的批处理实例上这么设。
    rate_limit_rpm: int = 600
    # 对外可见的地址（例如 https://agent.example.com）。企业微信/飞书的事件回调
    # 需要把完整 URL 填到厂商后台，而本机跑的是 127.0.0.1——那串地址填进去永远
    # 校验不通过。留空时界面会明说"收消息需要公网地址"，而不是给一个假地址。
    public_base_url: str = ""
    # 语义：关掉之后所有通道一律不投递（出站入站都停）。它是排查"半夜被推送吵醒"
    # 时的总闸，比逐条关通道快且不会漏。
    channels_enabled: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()
