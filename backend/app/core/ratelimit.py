"""阶段7 · 极简内存限流（固定窗口计数）。

为什么不上 slowapi/redis：这是单进程自部署的个人助手，内存计数就够。
目标只有两个 —— 挡住登录口令爆破，挡住 /chat 被刷爆（那是要花钱的接口）。

多副本部署时此实现不共享状态，需要换成 Redis；届时只要替换 ``hit()``。
"""

import time
from collections import defaultdict
from typing import Deque, Dict
from collections import deque

from fastapi import HTTPException, Request, status

from .config import settings

_WINDOW = 60.0  # 固定窗口长度（秒）

_buckets: Dict[str, Deque[float]] = defaultdict(deque)


def hit(key: str, limit: int) -> bool:
    """记一次访问。返回 True 表示放行，False 表示超限。"""
    now = time.monotonic()
    q = _buckets[key]
    # 清掉窗口外的旧记录，避免内存无限增长
    while q and now - q[0] > _WINDOW:
        q.popleft()
    if len(q) >= limit:
        return False
    q.append(now)
    return True


def _too_many(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=detail,
        headers={"Retry-After": "60"},
    )


def _client_ip(request: Request) -> str:
    # 反向代理场景优先取 X-Forwarded-For 的第一段
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def limit_login(request: Request) -> None:
    """按 IP 限流登录/注册，防口令爆破。用作路由依赖。"""
    if not settings.RATE_LIMIT_ENABLED:
        return
    if not hit(f"login:{_client_ip(request)}", settings.RATE_LIMIT_LOGIN_PER_MIN):
        raise _too_many("登录尝试过于频繁，请稍后再试")


def limit_chat(user_id: str) -> None:
    """按用户限流聊天接口。由路由在拿到 user_id 后手动调用。"""
    if not settings.RATE_LIMIT_ENABLED:
        return
    if not hit(f"chat:{user_id}", settings.RATE_LIMIT_CHAT_PER_MIN):
        raise _too_many("请求过于频繁，请稍后再试")
