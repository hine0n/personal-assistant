"""阶段7 · 用户表的持久化（PostgreSQL）。

与记忆/推送共用 core.database 的连接池。

关于 user_id 的取值：**第一个注册的账号，id 固定为 "default"**。
在加鉴权之前，所有数据都写在 user_id="default" 名下；让首个账号直接继承
这个 id，历史记忆与提醒自动归属，不需要任何数据迁移脚本。
之后注册的账号才生成随机 id。
"""

import re
import secrets
from typing import Optional

from ..core.database import get_pool
from .security import hash_password, verify_password

LEGACY_USER_ID = "default"

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.@-]{3,32}$")
MIN_PASSWORD_LEN = 6


async def setup() -> None:
    """创建用户表（幂等）。"""
    pool = await get_pool()
    async with pool.connection() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id            TEXT PRIMARY KEY,
                username      TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
    print("✅ 用户表（users）初始化完成")


async def count_users() -> int:
    pool = await get_pool()
    async with pool.connection() as conn:
        rows = await conn.execute("SELECT count(*) FROM users")
        return (await rows.fetchone())[0]


async def get_user_by_id(user_id: str) -> Optional[dict]:
    pool = await get_pool()
    async with pool.connection() as conn:
        rows = await conn.execute(
            "SELECT id, username, created_at FROM users WHERE id = %s", (user_id,)
        )
        row = await rows.fetchone()
    if not row:
        return None
    return {"id": row[0], "username": row[1], "created_at": str(row[2])}


def validate_credentials(username: str, password: str) -> Optional[str]:
    """返回错误说明；None 表示合法。"""
    if not _USERNAME_RE.match(username or ""):
        return "用户名需为 3-32 位的字母、数字或 _.@- 组合"
    if len(password or "") < MIN_PASSWORD_LEN:
        return f"密码至少 {MIN_PASSWORD_LEN} 位"
    return None


async def create_user(username: str, password: str) -> dict:
    """创建账号。用户名已存在时抛 ValueError。"""
    pool = await get_pool()
    # 首个账号继承历史数据的 user_id
    user_id = LEGACY_USER_ID if await count_users() == 0 else f"u_{secrets.token_hex(8)}"
    pw_hash = hash_password(password)
    async with pool.connection() as conn:
        exists = await conn.execute(
            "SELECT 1 FROM users WHERE username = %s", (username,)
        )
        if await exists.fetchone():
            raise ValueError("用户名已被占用")
        await conn.execute(
            "INSERT INTO users (id, username, password_hash) VALUES (%s, %s, %s)",
            (user_id, username, pw_hash),
        )
    return {"id": user_id, "username": username}


async def authenticate(username: str, password: str) -> Optional[str]:
    """校验账号密码，成功返回 user_id，失败返回 None。"""
    pool = await get_pool()
    async with pool.connection() as conn:
        rows = await conn.execute(
            "SELECT id, password_hash FROM users WHERE username = %s", (username,)
        )
        row = await rows.fetchone()
    if not row:
        # 用户不存在时也跑一次哈希，抹平「存在 vs 不存在」的响应时间差异，
        # 否则攻击者可据此枚举出哪些用户名是有效的。
        verify_password(password, "pbkdf2_sha256$200000$AAAA$AAAA")
        return None
    return row[0] if verify_password(password, row[1]) else None
