"""阶段6 · 提醒与设备令牌的持久化（PostgreSQL）。

与长期记忆共用 core.database 的连接池，避免开第二份连接。
所有函数都是异步的，且任何失败都向上抛出 —— 调用方（调度器 / API）
负责捕获并降级，绝不因为一次 DB 抖动把整个推送通道搞挂。
"""

from datetime import datetime
from typing import Optional

from ..core.database import get_pool


async def setup() -> None:
    """创建提醒表与设备令牌表（幂等）。"""
    pool = await get_pool()
    async with pool.connection() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS reminders (
                id          SERIAL PRIMARY KEY,
                user_id    TEXT NOT NULL,
                content    TEXT NOT NULL,
                fire_at    TIMESTAMPTZ NOT NULL,
                done       BOOLEAN NOT NULL DEFAULT FALSE,
                fired_at   TIMESTAMPTZ,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_reminders_due "
            "ON reminders (user_id, fire_at) WHERE NOT done"
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS device_tokens (
                user_id  TEXT NOT NULL,
                token    TEXT NOT NULL,
                platform TEXT NOT NULL DEFAULT 'android',
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (user_id, token)
            )
            """
        )
    print("✅ 推送表（reminders / device_tokens）初始化完成")


async def add_reminder(
    user_id: str, content: str, fire_at: datetime
) -> int:
    """写入一条提醒，返回其 id。"""
    pool = await get_pool()
    async with pool.connection() as conn:
        row = await conn.execute(
            "INSERT INTO reminders (user_id, content, fire_at) "
            "VALUES (%s, %s, %s) RETURNING id",
            (user_id, content, fire_at),
        )
        rid = (await row.fetchone())[0]
    return rid


async def list_reminders(
    user_id: str, include_done: bool = False
) -> list[dict]:
    """列出某用户的提醒，按触发时间升序。"""
    pool = await get_pool()
    sql = (
        "SELECT id, content, fire_at, done, fired_at, created_at FROM reminders "
        "WHERE user_id = %s"
    )
    args: tuple = (user_id,)
    if not include_done:
        sql += " AND NOT done"
    sql += " ORDER BY fire_at ASC"
    async with pool.connection() as conn:
        rows = await conn.execute(sql, args)
        cols = [d.name for d in rows.description]
        return [dict(zip(cols, r)) for r in await rows.fetchall()]


async def delete_reminder(reminder_id: int, user_id: str) -> bool:
    """删除某用户的一条提醒（防越权：必须匹配 user_id）。返回是否删到。"""
    pool = await get_pool()
    async with pool.connection() as conn:
        res = await conn.execute(
            "DELETE FROM reminders WHERE id = %s AND user_id = %s",
            (reminder_id, user_id),
        )
        return res.rowcount > 0


async def take_due_reminders(now: datetime) -> list[dict]:
    """原子地取出并标记所有「到点且尚未推送过」的提醒，返回它们的内容。

    只把 fired_at 置为当前时间（不立即置 done）：这样调度器每轮不会再选中它
    （避免重复推送），但它会一直留在列表里、等待用户在 App 里点「知道了」
    才标记 done。若用户当时没开 App，下次打开仍能在列表里看到这条待确认提醒。

    用 CTE + UPDATE ... RETURNING 一次性完成「取 + 标记」，避免并发
    调度实例重复推送同一条提醒（多副本部署也安全）。
    """
    pool = await get_pool()
    async with pool.connection() as conn:
        rows = await conn.execute(
            """
            WITH due AS (
                SELECT id FROM reminders
                WHERE NOT done AND fired_at IS NULL AND fire_at <= %s
            )
            UPDATE reminders r SET fired_at = now()
            FROM due WHERE r.id = due.id
            RETURNING r.id, r.user_id, r.content, r.fire_at
            """,
            (now,),
        )
        cols = [d.name for d in rows.description]
        return [dict(zip(cols, r)) for r in await rows.fetchall()]


async def ack_reminder(reminder_id: int, user_id: str) -> bool:
    """确认一条提醒（用户点「知道了」）。只动自己名下的、尚未确认的。

    返回是否真的改到了一行：已经 done 的再次确认不会报错，只是返回 False。
    """
    pool = await get_pool()
    async with pool.connection() as conn:
        res = await conn.execute(
            "UPDATE reminders SET done = TRUE WHERE id = %s AND user_id = %s AND NOT done",
            (reminder_id, user_id),
        )
        return res.rowcount > 0


async def register_device_token(
    user_id: str, token: str, platform: str = "android"
) -> None:
    """登记一个设备令牌（FCM 推送目标）。同一 user_id+token 幂等。"""
    pool = await get_pool()
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO device_tokens (user_id, token, platform) "
            "VALUES (%s, %s, %s) "
            "ON CONFLICT (user_id, token) DO UPDATE SET platform = EXCLUDED.platform",
            (user_id, token, platform),
        )


async def list_device_tokens(user_id: str) -> list[str]:
    """返回某用户已登记的全部设备令牌。"""
    pool = await get_pool()
    async with pool.connection() as conn:
        rows = await conn.execute(
            "SELECT token FROM device_tokens WHERE user_id = %s", (user_id,)
        )
        return [r[0] for r in await rows.fetchall()]
