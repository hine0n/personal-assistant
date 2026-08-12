"""阶段6 · 主动推送模块。

包含：
- store：提醒 / 设备令牌的 PostgreSQL 存储（与长期记忆共用连接池）
- notifier：WebSocket 连接中心，按 user_id 实时分发推送
- fcm：可选的 FCM 网关（配置 FCM_SERVER_KEY 后启用，否则静默跳过）
- scheduler：后台定时轮询，到点后触发推送
- extractor：从用户自然语言里抽取「提醒意图 + 时间」
"""

from .store import setup

__all__ = ["setup"]
