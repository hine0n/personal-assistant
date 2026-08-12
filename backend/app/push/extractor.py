"""阶段6 · 从用户自然语言里抽取提醒。

策略：先用一层便宜的关键词预筛，命中才调 LLM（省钱、不拖慢每条消息）。
LLM 负责把「10分钟后提醒我喝水」「明天下午3点开会」之类的中文/英文
相对/绝对时间，换算成**绝对本地时间**的 ISO 字符串。

返回结构：{"is_reminder": bool, "content": str, "fire_at": "YYYY-MM-DD HH:MM:SS"}
解析失败或模型不配合时返回 None，绝不抛异常阻断对话。
"""

import json
import re
import time
from datetime import datetime, timezone
from typing import Optional

from ..core.llm import get_llm

# 廉价预筛：消息里完全没有这些词，基本不可能是提醒意图，跳过 LLM 调用。
_KEYWORDS = (
    "提醒", "记得", "到点", "定时", "闹钟", "别忘", "别忘了",
    "分钟后", "分钟后", "小时", "点钟", "点整", "早上", "上午", "中午",
    "下午", "晚上", "明天", "后天", "下周", "下个月", "大后天",
    "remind", "reminder", "alarm", "notify me", "in ", " minutes", " hours",
)


def _looks_like_reminder(text: str) -> bool:
    low = text.lower()
    return any(k in low for k in _KEYWORDS)


def _extract_json(text: str) -> Optional[dict]:
    """从模型输出里尽量抠出第一个 JSON 对象。"""
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001
        pass
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:  # noqa: BLE001
        return None


async def extract_reminder(text: str) -> Optional[dict]:
    """解析用户消息，命中提醒则返回 {content, fire_at(datetime)}，否则 None。"""
    if not _looks_like_reminder(text):
        return None

    now_local = datetime.now()
    now_str = now_local.strftime('%Y-%m-%d %H:%M:%S')
    prompt = (
        "你是提醒抽取器。判断用户是否想在未来某个时刻收到提醒。\n"
        f"当前本地时间：{now_str}（服务器所在时区）。\n\n"
        "只输出一个 JSON，不要任何解释：\n"
        '{"is_reminder": true/false, '
        '"content": "提醒的具体内容（简洁，去掉\'提醒我\'等套话）", '
        '"fire_at": "YYYY-MM-DD HH:MM:SS（换算成上面的本地时区绝对时间）"}\n\n'
        "规则：\n"
        "- 相对时间（如「10分钟后」「2小时后」）用当前时间推算。\n"
        "- 绝对时间（如「明天下午3点」「今天21:30」）换算成具体日期时间。\n"
        "- 如果无法确定未来时间或用户并非在设提醒，is_reminder 为 false。\n\n"
        f"用户消息：{text}"
    )
    try:
        resp = await get_llm().ainvoke([("system", prompt)])
        data = _extract_json(resp.content or "")
        if not data or not data.get("is_reminder"):
            return None
        content = (data.get("content") or "").strip()
        fire_at_raw = (data.get("fire_at") or "").strip()
        if not content or not fire_at_raw:
            return None
        # 兼容多种分隔符
        fire_at_str = fire_at_raw.replace("T", " ").replace("/", "-")
        # LLM 输出的是服务器本地时区的绝对时间；系统其它部分统一按 UTC 存储/比较，
        # 所以这里用 time.mktime（会按系统本地时区/DST 规则解释）转成 UTC。
        fire_at_struct = time.strptime(fire_at_str, "%Y-%m-%d %H:%M:%S")
        fire_at = datetime.fromtimestamp(time.mktime(fire_at_struct), tz=timezone.utc)
        # 拒绝过去时间（除非就在 1 分钟内，避免边界抖动）
        if (fire_at - datetime.now(timezone.utc)).total_seconds() < -60:
            return None
        return {"content": content, "fire_at": fire_at}
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  提醒抽取异常（已忽略）：{type(e).__name__}: {e}")
        return None
