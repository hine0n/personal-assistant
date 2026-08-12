"""阶段6 · WebSocket 推送中心。

按 user_id 维护在线连接，到点提醒时把 payload 推送给该用户的所有在线连接。
同一用户可能在 Web + Android 同时在线，因此一个 user_id 对应一组连接。

发送时对每个连接加 asyncio.Lock，避免并发 send 把帧交错损坏
（Starlette 的 WebSocket.send_text/send_json 不是线程/协程安全的）。
"""

from __future__ import annotations

import asyncio
from typing import Set

from fastapi import WebSocket


class PushHub:
    def __init__(self) -> None:
        # user_id -> 该用户的所有在线连接
        self._conns: dict[str, Set[WebSocket]] = {}
        # 每个连接一把锁，避免并发推送互相穿插
        self._locks: dict[WebSocket, asyncio.Lock] = {}

    def connect(self, user_id: str, ws: WebSocket) -> None:
        self._conns.setdefault(user_id, set()).add(ws)
        self._locks[ws] = asyncio.Lock()

    def disconnect(self, user_id: str, ws: WebSocket) -> None:
        self._locks.pop(ws, None)
        conns = self._conns.get(user_id)
        if conns:
            conns.discard(ws)
            if not conns:
                self._conns.pop(user_id, None)

    async def send_to_user(self, user_id: str, payload: dict) -> int:
        """把 payload 推送给该用户的所有在线连接，返回实际送达的连接数。"""
        conns = list(self._conns.get(user_id, set()))
        sent = 0
        for ws in conns:
            lock = self._locks.get(ws)
            try:
                if lock is not None:
                    async with lock:
                        await ws.send_json(payload)
                else:
                    await ws.send_json(payload)
                sent += 1
            except Exception:  # noqa: BLE001
                # 连接已失效：清理掉，下次心跳/重连会重建
                self.disconnect(user_id, ws)
        return sent


# 全局单例：调度器与 WS 端点共用
hub = PushHub()
