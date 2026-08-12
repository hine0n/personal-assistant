"""阶段6 · 主动推送的对外接口。

- POST   /api/v1/reminders            手动创建提醒
- GET    /api/v1/reminders            列出当前用户的提醒
- DELETE /api/v1/reminders/{id}       删除某条提醒
- POST   /api/v1/push/device-token    登记 FCM 设备令牌（真机推送用）
- WS     /api/v1/ws/{user_id}?token=  实时推送通道

提醒也可由聊天自动创建（见 chat.py 的提醒抽取）：用户说「10分钟后提醒我喝水」，
后台解析后写入 reminders，到点在 /ws 通道主动推给前端。

阶段7：REST 接口的 user_id 一律取自 JWT；WebSocket 在 accept() 之前校验
查询参数里的 token，且 token 内的身份必须与路径 user_id 一致，
否则以 4401 关闭连接 —— 杜绝「冒充任意 user_id 收别人推送」。
"""

from datetime import datetime, timezone
from typing import Optional

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    WebSocket,
    WebSocketDisconnect,
)
from pydantic import BaseModel

from ...core.security import get_current_user, resolve_ws_user
from ...push import store as push_store
from ...push.notifier import hub

router = APIRouter()

# WebSocket 关闭码（4000-4999 为应用自定义区间）
WS_UNAUTHORIZED = 4401


# ---------------- 请求体 ----------------

class ReminderCreate(BaseModel):
    content: str
    # 触发时间，ISO8601，例如 "2026-08-07 16:30:00" 或 "2026-08-07T16:30:00"
    fire_at: str


class DeviceTokenRegister(BaseModel):
    token: str
    platform: str = "android"


# ---------------- 提醒 REST ----------------

@router.post("/reminders")
async def create_reminder(
    body: ReminderCreate, user_id: str = Depends(get_current_user)
):
    if not body.content.strip():
        raise HTTPException(status_code=400, detail="content 不能为空")
    # 前端统一用 toISOString() 发 UTC 时间；这里按 UTC 解析成带时区时间再存，
    # 否则 naive datetime 会被 Postgres(Docker 默认 UTC) 当作 UTC 解释，
    # 与本地时间差 8 小时（东八区），导致提醒错时发生。
    raw = body.fire_at.strip().replace("T", " ").replace("/", "-")
    try:
        dt = datetime.fromisoformat(raw)
        fire_at = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="fire_at 格式应为 YYYY-MM-DD HH:MM:SS（UTC / 本地时间）",
        )
    if (fire_at - datetime.now(timezone.utc)).total_seconds() < -60:
        raise HTTPException(status_code=400, detail="fire_at 不能是过去的时间")
    try:
        rid = await push_store.add_reminder(
            user_id=user_id, content=body.content.strip(), fire_at=fire_at
        )
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")
    return {"id": rid, "user_id": user_id, "content": body.content.strip(), "fire_at": raw}


@router.get("/reminders")
async def list_reminders(
    include_done: bool = False, user_id: str = Depends(get_current_user)
):
    try:
        items = await push_store.list_reminders(user_id, include_done=include_done)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")
    return {"user_id": user_id, "total": len(items), "items": items}


@router.delete("/reminders/{reminder_id}")
async def delete_reminder(reminder_id: int, user_id: str = Depends(get_current_user)):
    try:
        ok = await push_store.delete_reminder(reminder_id, user_id)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")
    if not ok:
        raise HTTPException(status_code=404, detail="提醒不存在或不属于该用户")
    return {"ok": True}


@router.post("/reminders/{reminder_id}/ack")
async def ack_reminder(reminder_id: int, user_id: str = Depends(get_current_user)):
    """确认一条提醒（用户在 App 里点「知道了」时调用）。

    只把名下、尚未确认的提醒置为 done；重复确认或已确认的返回 404，
    方便前端判断这条提醒是否还有效。
    """
    try:
        ok = await push_store.ack_reminder(reminder_id, user_id)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")
    if not ok:
        raise HTTPException(status_code=404, detail="提醒不存在、不属于该用户或已确认")
    return {"ok": True}


@router.post("/push/device-token")
async def register_token(
    body: DeviceTokenRegister, user_id: str = Depends(get_current_user)
):
    if not body.token.strip():
        raise HTTPException(status_code=400, detail="token 不能为空")
    try:
        await push_store.register_device_token(
            user_id, body.token.strip(), body.platform
        )
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")
    return {"ok": True}


# ---------------- WebSocket 实时推送 ----------------

@router.websocket("/ws/{user_id}")
async def push_ws(
    websocket: WebSocket, user_id: str, token: Optional[str] = Query(None)
):
    """实时推送通道。必须带 ``?token=<JWT>``，且其身份与路径 user_id 一致。

    浏览器的 WebSocket API 无法自定义请求头，所以 token 只能走查询参数
    （这也是业界通行做法）。因此务必用 wss:// 部署，避免 URL 中的 token
    在链路上明文暴露。
    """
    authed = resolve_ws_user(token)
    if not authed or authed != user_id:
        # 必须先 accept 再 close，否则部分客户端只会收到笼统的握手失败，
        # 拿不到我们自定义的 4401，前端就无法据此跳转登录。
        await websocket.accept()
        await websocket.close(code=WS_UNAUTHORIZED, reason="未授权")
        return

    await websocket.accept()
    hub.connect(user_id, websocket)
    try:
        # 建立连接即回一个握手，方便前端判断通道已就绪
        await websocket.send_json({"type": "connected", "user_id": user_id})
        # 阻塞在接收上：客户端主动关闭会抛 WebSocketDisconnect，从而退出。
        # 推送由调度器从别的协程 send_json 过来，与这里的接收互不干扰。
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        hub.disconnect(user_id, websocket)
