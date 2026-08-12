"""阶段6 · FCM 网关（可选）。

只在配置了 FCM_SERVER_KEY 时启用；否则 send_fcm 直接 no-op 返回，
不影响 WebSocket 主推送通道。

使用 FCM 旧版 HTTP 接口（无需 OAuth2 / 服务账号），对一个已登记的
设备令牌发单播通知。多设备则对每个令牌各发一次。

注意：FCM 端到端可用还需「客户端把设备令牌注册上来」
（见 api/v1/push.py 的 POST /push/device-token），否则没有发送目标。
本机（开发机）通常没有 Android 设备，因此这条通道默认是「接好但空跑」，
真机调试时在 App 里调用注册接口即可激活。
"""

import json
import urllib.request
from typing import Optional

from ..core.config import settings
from .store import list_device_tokens


def _is_enabled() -> bool:
    return bool(settings.FCM_SERVER_KEY)


async def send_fcm(user_id: str, title: str, body: str) -> int:
    """向该用户的所有登记设备发送 FCM 通知，返回成功发送条数。

    未配置 FCM_SERVER_KEY 或该用户没有登记设备时返回 0（静默跳过）。
    """
    if not _is_enabled():
        return 0
    try:
        tokens = await list_device_tokens(user_id)
    except Exception:  # noqa: BLE001
        return 0
    if not tokens:
        return 0

    sent = 0
    url = "https://fcm.googleapis.com/fcm/send"
    headers = {
        "Authorization": f"key={settings.FCM_SERVER_KEY}",
        "Content-Type": "application/json",
    }
    for token in tokens:
        data = json.dumps(
            {
                "to": token,
                "notification": {"title": title, "body": body},
                "data": {"user_id": user_id},
            }
        ).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:  # noqa: S310
                if resp.status == 200:
                    sent += 1
        except Exception:  # noqa: BLE001
            # 单条失败不影响其他设备
            continue
    return sent
