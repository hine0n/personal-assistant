"""阶段6 · 定时调度器。

一个常驻后台协程，按 PUSH_POLL_INTERVAL 周期性扫描已到点的提醒，
取出后通过 WebSocket（以及可选的 FCM）主动推送给用户。

设计要点：
- 数据库不可用时静默跳过本轮（不崩、不刷屏），等恢复后下一轮继续。
- 取任务走 store.take_due_reminders 的「取+标记」原子操作，多副本也不重复推。
- 调度器本身不依赖请求上下文，独立运行在整个应用生命周期内。
"""

import asyncio
from datetime import datetime, timezone

from ..core.config import settings
from ..core import database
from . import store
from .notifier import hub
from . import fcm


async def _fire_one(reminder: dict) -> None:
    user_id = reminder["user_id"]
    payload = {
        "type": "reminder",
        "id": reminder["id"],
        "content": reminder["content"],
        "fire_at": reminder["fire_at"].isoformat() if reminder.get("fire_at") else None,
    }
    sent = await hub.send_to_user(user_id, payload)
    # FCM（仅当配置了密钥且用户有登记设备时才真正发出）
    await fcm.send_fcm(user_id, title="提醒", body=reminder["content"])
    if sent:
        print(f"🔔 已推送提醒 → user={user_id}: {reminder['content']}")


async def scheduler_loop() -> None:
    """主循环：周期性扫描并推送。仅在 PUSH_ENABLED 时由 lifespan 启动。"""
    while True:
        await asyncio.sleep(settings.PUSH_POLL_INTERVAL)
        if not database.DB_READY:
            continue  # 数据库没起来，跳过本轮
        try:
            # 必须用 UTC 的「现在」与 TIMESTAMPTZ 比较：前端发来的 fire_at 按
            # UTC 存储，Postgres(Docker) 默认按 UTC 解释时间。若用本地 naive
            # datetime.now()，会凭空差出 8 小时（东八区），导致提醒错时发生甚至
            # 一创建就触发。
            due = await store.take_due_reminders(datetime.now(timezone.utc))
            for r in due:
                await _fire_one(r)
        except Exception as e:  # noqa: BLE001
            # 单轮异常不影响后续轮次
            print(f"⚠️  提醒调度异常（已忽略，下轮重试）：{type(e).__name__}: {e}")


def start_scheduler() -> asyncio.Task:
    """在事件循环内启动调度器，返回 Task 句柄（供关闭时 cancel）。"""
    return asyncio.create_task(scheduler_loop())
