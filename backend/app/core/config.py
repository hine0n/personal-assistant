from typing import Optional

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    DATABASE_URL: str = "postgresql://admin:secret@localhost:5432/agent_memory"
    # 占位符：请在 .env 中填入真实 key。ChatOpenAI 直接读这个字段，不依赖环境变量。
    OPENAI_API_KEY: str = "your-api-key-here"
    # 可选：自定义 base_url，用于接入本地模型（Ollama / vLLM）或国产模型
    OPENAI_BASE_URL: Optional[str] = None
    # 模型与温度（gpt-3.5-turbo 已逐步下线，默认换用更便宜好用的 gpt-4o-mini）
    MODEL_NAME: str = "gpt-4o-mini"
    TEMPERATURE: float = 0.7

    # ---------- LLM 健壮性（timeout / 重试 / 备用模型 / 熔断）----------
    # 单次 LLM 调用超时（秒）。设 0/负数表示不限制（交给底层 SDK 默认）。
    LLM_TIMEOUT: float = 60.0
    # SDK 自动重试次数（仅对瞬时 429/5xx 退避）。与下面的熔断协同工作。
    LLM_MAX_RETRIES: int = 3
    # 备用模型（可选）：主模型连续失败达到阈值时自动切换。留空则不启用备用。
    # 一般填同一 base_url 下的另一个模型名（如 deepseek-chat / deepseek-coder）。
    LLM_FALLBACK_MODEL: Optional[str] = None
    # 备用模型的 base_url / key（可选）；留空则复用主模型的 OPENAI_BASE_URL / OPENAI_API_KEY。
    LLM_FALLBACK_BASE_URL: Optional[str] = None
    LLM_FALLBACK_API_KEY: Optional[str] = None
    # 简单熔断：主模型连续失败达到该次数后，在 LLM_CIRCUIT_OPEN_SECONDS 秒内
    # 直接快速失败（不再打主模型，直接尝试备用；无备用则抛 LLMUnavailableError）。
    LLM_CIRCUIT_FAILURE_THRESHOLD: int = 5
    LLM_CIRCUIT_OPEN_SECONDS: int = 30

    # ---------- 长期记忆（阶段2）----------
    # 是否启用长期记忆（检索 + 抽取）。关闭后行为退回阶段4。
    MEMORY_ENABLED: bool = True
    # 每轮对话最多召回多少条长期记忆注入到专家提示词
    MEMORY_TOP_K: int = 5
    # 向量检索的最小相似度阈值（0~1，越大越严格）。低于阈值的记忆不注入。
    MEMORY_MIN_SCORE: float = 0.30
    # 是否在每轮结束后用 LLM 抽取长期事实（后台异步执行，不阻塞响应）
    MEMORY_EXTRACT_ENABLED: bool = True

    # ---------- Embedding（可选，用于向量检索）----------
    # 说明：DeepSeek 官方 API **不提供** /embeddings 接口。
    # 不配置下面这些时，长期记忆会自动降级为关键词检索，功能依然可用。
    # 想要真正的语义检索，可填任意 OpenAI 兼容的 embedding 端点，例如：
    #   硅基流动  EMBEDDING_BASE_URL=https://api.siliconflow.cn/v1
    #             EMBEDDING_MODEL=BAAI/bge-m3          EMBEDDING_DIM=1024
    #   OpenAI    EMBEDDING_BASE_URL=https://api.openai.com/v1
    #             EMBEDDING_MODEL=text-embedding-3-small  EMBEDDING_DIM=1536
    #   本地 Ollama EMBEDDING_BASE_URL=http://localhost:11434/v1
    #             EMBEDDING_MODEL=bge-m3               EMBEDDING_DIM=1024
    EMBEDDING_API_KEY: Optional[str] = None
    EMBEDDING_BASE_URL: Optional[str] = None
    EMBEDDING_MODEL: str = "BAAI/bge-m3"
    # 必须与所选模型的实际输出维度一致；建表后不可随意更改（改了需重建表）
    EMBEDDING_DIM: int = 1024

    # ---------- 主动推送（阶段6）----------
    # 总开关：关闭后不启动定时调度器、不做提醒抽取，聊天行为退回阶段5。
    PUSH_ENABLED: bool = True
    # 调度器轮询间隔（秒）：到点后最多延迟这么久推送给用户。
    PUSH_POLL_INTERVAL: int = 5
    # FCM（Android 推送）服务密钥（Firebase 控制台 → 项目设置 → 云消息传递 → 服务器密钥）。
    # 留空则 FCM 通道自动禁用，仅用 WebSocket 推送（Web/本地足够）。
    FCM_SERVER_KEY: Optional[str] = None

    # ---------- 鉴权（阶段7）----------
    # JWT 签名密钥。留空则每次启动生成随机密钥（重启后旧 token 全部失效），
    # 仅适合本地开发；正式部署务必在 .env 里配一个长随机串：
    #   python -c "import secrets; print(secrets.token_urlsafe(48))"
    JWT_SECRET: str = ""
    # 访问令牌有效期（分钟）。默认 7 天，个人助手无需频繁重登。
    JWT_EXPIRE_MINUTES: int = 60 * 24 * 7
    # 允许跨域的前端源，逗号分隔。不要再用 "*"（会让任意网页调用你的接口）。
    CORS_ORIGINS: str = "http://localhost:5173,http://127.0.0.1:5173,https://localhost,capacitor://localhost"
    # 是否开放注册。单人自用时建议注册完第一个账号后置为 false，防止别人注册。
    ALLOW_REGISTRATION: bool = True

    # ---------- 天气助手（阶段10）----------
    # 和风天气 QWeather API key（开发版免费，含实时/预报/生活指数）。
    # 申请：https://console.qweather.com/ → 创建项目 → 拿到 KEY。
    QWEATHER_API_KEY: Optional[str] = None
    # 开发版用 devapi.qweather.com；标准版（付费）用 api.qweather.com
    QWEATHER_BASE_URL: str = "https://devapi.qweather.com"
    # 未提供定位时的兜底位置（留空则要求用户给城市/开定位）。
    # 可填 "经度,纬度"（QWeather 格式）或城市名（会走地理编码解析）。
    WEATHER_DEFAULT_LOCATION: Optional[str] = None

    # ---------- 快递助手（阶段10）----------
    # 数据源：mock（假数据，仅演示流程）| kuaidi100（快递100企业版·手机号查快递）
    EXPRESS_PROVIDER: str = "mock"
    # 快递100 企业版：在 https://api.kuaidi100.com/ 注册企业账号后拿到
    EXPRESS_API_KEY: Optional[str] = None  # 接入方 api 账户标识（key）
    EXPRESS_API_SECRET: Optional[str] = None  # 签名用 secret
    # 快递100「手机号查快递」接口地址（一般无需改动）
    EXPRESS_KUAIDI100_PHONE_URL: str = "https://poll.kuaidi100.com/api/query/phone"

    # ---------- 限流（阶段7）----------
    RATE_LIMIT_ENABLED: bool = True
    # 聊天类接口：每用户每分钟最多几次
    RATE_LIMIT_CHAT_PER_MIN: int = 20
    # 登录/注册：每 IP 每分钟最多几次（防口令爆破）。
    # 20 次/分钟对真人绰绰有余，对爆破则是致命减速（每天上限约 2.9 万次）。
    RATE_LIMIT_LOGIN_PER_MIN: int = 20

    class Config:
        env_file = ".env"
        # 允许 .env 中存在未在此声明的键（例如仅供 docker-compose 使用的变量）
        extra = "ignore"


settings = Settings()
