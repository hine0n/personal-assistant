"""天气工具：对接和风天气 QWeather（开发版免费，含实时/预报/生活指数）。

位置约定：
- 前端传来 "纬度,经度"（navigator.geolocation 的 lat,lon 顺序），这里转成
  QWeather 要求的 "经度,纬度"。
- 也支持直接传城市名，走 /geo/v2/city/lookup 解析成 LocationID。

无 API key 时 ``get_weather`` 返回 ``None``，由专家节点提示用户配置。
"""

from __future__ import annotations

import re
from typing import Optional

import httpx

from ..core.config import settings

# 城市名地理编码用
_COORD_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")

# 生活指数类型：3=穿衣, 5=紫外线, 8=舒适度, 9=感冒
_INDICES_TYPES = "3,5,8,9"

# 常用城市 → QWeather LocationID 本地表。
# 用途：避开受限的 GeoAPI（新账号默认可能没在「安全限制」里放开 GeoAPI，
# 一调就 403 Security Restriction）。常用城市直接本地命中，免网络地理编码。
# 不在表里的城市会退回网络 GeoAPI；若也失败则提示用户。
_CITY_IDS = {
    "北京": "101010100", "上海": "101020100", "天津": "101030100", "重庆": "101040100",
    "哈尔滨": "101050101", "长春": "101060101", "沈阳": "101070101", "大连": "101070201",
    "呼和浩特": "101080101", "石家庄": "101090101", "太原": "101100101", "西安": "101110101",
    "济南": "101120101", "青岛": "101120201", "烟台": "101120501", "潍坊": "101120601",
    "临沂": "101120901", "乌鲁木齐": "101130101", "拉萨": "101140101", "西宁": "101150101",
    "兰州": "101160101", "银川": "101170101", "郑州": "101180101", "洛阳": "101180901",
    "南京": "101190101", "苏州": "101190401", "无锡": "101190201", "南通": "101190501",
    "徐州": "101190801", "武汉": "101200101", "杭州": "101210101", "宁波": "101210401",
    "嘉兴": "101210301", "绍兴": "101210501", "温州": "101210701", "合肥": "101220101",
    "福州": "101230101", "厦门": "101230201", "泉州": "101230501", "南昌": "101240101",
    "长沙": "101250101", "贵阳": "101260101", "成都": "101270101", "广州": "101280101",
    "深圳": "101280601", "珠海": "101280701", "佛山": "101280800", "东莞": "101281101",
    "南宁": "101300101", "桂林": "101300501", "昆明": "101290101", "海口": "101310101",
    "三亚": "101310201", "香港": "101320101", "澳门": "101330101", "台北": "101340101",
}


def _local_city_id(city: str) -> Optional[str]:
    """本地城市表查 LocationID。先精确匹配，再去「市/省/自治区」等后缀再试。"""
    if not city:
        return None
    if city in _CITY_IDS:
        return _CITY_IDS[city]
    trimmed = re.sub(r"(市|省|自治区|特别行政区|地区|自治州)$", "", city)
    return _CITY_IDS.get(trimmed)

# 从用户文本抽取「目的地」城市名。覆盖常见说法：
#   「去/到/前往 X」「X 的天气」「X 天气」「X 下雨/降温」等。
# 这是启发式：先按正则抓候选，再清洗尾部时间词/活动续词，并排除纯活动词
# （避免把「去跑步」当成目的地）。命中即优先于设备定位去查该地。
_TIME_WORDS = {
    "今天", "明天", "后天", "前天", "昨天", "这周", "下周",
    "本周", "本月", "今年", "上午", "下午", "晚上", "中午", "早晨", "凌晨",
}
# 纯活动词：跟在「去/到」后面时不是地点，必须排除
_ACTIVITY_WORDS = {
    "跑步", "运动", "散步", "健身", "游泳", "打球", "跳舞", "看书", "读书",
    "睡觉", "吃饭", "逛街", "上班", "上课", "开会", "买菜", "取件", "寄件", "遛弯",
}
# 候选城市名尾部可能粘连的续词，清洗掉
_SUFFIX_CLEAN = [
    "明天", "后天", "今天", "前天", "昨天", "上午", "下午", "晚上", "中午",
    "早晨", "凌晨", "玩", "旅游", "出差", "那边", "那里", "看看", "转转",
    "一下", "了", "吗", "呢", "呀", "度假", "探亲", "几天", "开会", "上班",
    "上课", "吃饭", "健身", "运动", "散步", "游泳", "取件", "寄件",
]
_DEST_PATTERNS = [
    # 动词引导：去/到 X（X 后常跟旅游/出差/玩/那边 等）
    re.compile(r"(?:去|到|前往|去往|想去|打算去|准备去|要去)\s*([\u4e00-\u9fa5]{2,4})"),
    # 地名 + 天气类关键词（强信号）
    re.compile(r"([\u4e00-\u9fa5]{2,4})\s*(?:的)?\s*(?:天气|气温|温度|穿什么|带伞|出行|下雨|降温|冷不冷|热不冷)"),
]


def extract_destination(text: Optional[str]) -> Optional[str]:
    """从用户文本抽取目的地城市名。抽不到返回 None（调用方退回设备定位）。"""
    if not text:
        return None
    for pat in _DEST_PATTERNS:
        m = pat.search(text)
        if not m:
            continue
        cand = m.group(1)
        # 清洗尾部时间词 / 活动续词
        for s in _SUFFIX_CLEAN:
            if cand.endswith(s) and len(cand) > len(s):
                cand = cand[: -len(s)]
        if not cand or cand in _TIME_WORDS or cand in _ACTIVITY_WORDS:
            continue
        return cand
    return None


def _normalize_location(loc: str) -> tuple[str, bool]:
    """返回 (给 QWeather 的 location 参数, 是否已是坐标)。

    输入 "纬度,经度" → 转成 "经度,纬度"（QWeather 格式），标记 is_coord=True。
    输入城市名 → 原样返回，is_coord=False（调用方需先做地理编码）。
    """
    m = _COORD_RE.match(loc)
    if m:
        lat, lon = m.group(1), m.group(2)
        return f"{lon},{lat}", True
    return loc.strip(), False


async def _geo_lookup(city: str) -> Optional[str]:
    """城市名 → QWeather LocationID。失败返回 None。"""
    if not settings.QWEATHER_API_KEY:
        return None
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(
                f"{settings.QWEATHER_BASE_URL}/geo/v2/city/lookup",
                params={"location": city, "key": settings.QWEATHER_API_KEY},
            )
            data = r.json()
        if data.get("code") == "200" and data.get("location"):
            return data["location"][0]["id"]
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  地理编码失败（{city}）：{type(e).__name__}: {e}")
    return None


async def get_weather(location: Optional[str]) -> Optional[dict]:
    """获取某个位置的天气概览。返回结构化 dict，失败/未配置返回 None。"""
    if not settings.QWEATHER_API_KEY:
        return None

    loc = location or settings.WEATHER_DEFAULT_LOCATION
    if not loc:
        return None

    q_loc, is_coord = _normalize_location(loc)
    if not is_coord:
        # 先查本地城市表（省一次网络调用，也避开受限的 GeoAPI）；
        # 未命中再走网络 GeoAPI；都失败才报错。
        geo = _local_city_id(q_loc) or await _geo_lookup(q_loc)
        if not geo:
            return {
                "error": (
                    f"无法将城市名「{q_loc}」解析为 QWeather 地点。"
                    "若不在内置城市表，请检查 QWEATHER_BASE_URL 是否为控制台私有 API Host，"
                    "并在项目「安全限制」中放开 GeoAPI。"
                )
            }
        q_loc = geo

    key = settings.QWEATHER_API_KEY
    base = settings.QWEATHER_BASE_URL
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            now_r = await client.get(
                f"{base}/v7/weather/now", params={"location": q_loc, "key": key}
            )
            hours_r = await client.get(
                f"{base}/v7/weather/24h", params={"location": q_loc, "key": key}
            )
            idx_r = await client.get(
                f"{base}/v7/indices/1d",
                params={"location": q_loc, "key": key, "type": _INDICES_TYPES},
            )
            now = now_r.json()
            hours = hours_r.json()
            idx = idx_r.json()
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  天气请求失败：{type(e).__name__}: {e}")
        return None

    if now.get("code") != "200":
        # 兼容新旧两种返回结构，提取可读错误，避免静默失败让用户以为"查不到"
        err = now.get("error") or {}
        code = now.get("code") or err.get("status")
        msg = now.get("message") or err.get("detail") or err.get("title") or "未知错误"
        return {
            "error": (
                f"QWeather 返回 {code}：{msg}。"
                "若为 Invalid Host，请将 .env 的 QWEATHER_BASE_URL 改为"
                "控制台「设置」中的私有 API Host（形如 xxx.qweatherapi.com）。"
            )
        }

    result: dict = {
        "location_name": now.get("location", [{}])[0].get("name")
        if isinstance(now.get("location"), list)
        else None,
        "now": None,
        "hours_summary": "",
        "precip_soon": False,
        "indices": [],
    }

    now_obj = (now.get("now") or {})
    if now_obj:
        result["now"] = {
            "temp": now_obj.get("temp"),
            "feels": now_obj.get("feelsLike"),
            "text": now_obj.get("text"),
            "humidity": now_obj.get("humidity"),
            "wind_scale": now_obj.get("windScale"),
        }

    # 24h 降水概率：取前 12 个小时的最大值，并判断是否会下雨/雪
    if isinstance(hours.get("hourly"), list):
        upcoming = hours["hourly"][:12]
        max_pop = 0
        will_precip = False
        for h in upcoming:
            try:
                pop = int(h.get("pop") or 0)
            except (TypeError, ValueError):
                pop = 0
            max_pop = max(max_pop, pop)
            text = (h.get("text") or "")
            if any(k in text for k in ("雨", "雪", "阵雨", "雷")):
                will_precip = True
        result["precip_soon"] = will_precip or max_pop >= 60
        result["hours_summary"] = f"未来12小时降水概率最高 {max_pop}%" + (
            "，预计有降水" if will_precip else ""
        )

    if isinstance(idx.get("daily"), list):
        for it in idx["daily"]:
            result["indices"].append(
                {
                    "name": it.get("name"),
                    "category": it.get("category"),
                    "text": it.get("text"),
                }
            )

    return result


def format_weather_summary(data: Optional[dict]) -> str:
    """把结构化天气数据格式化成给 LLM 的上下文文本。"""
    if not data:
        return "（未能获取天气数据：可能未配置 QWEATHER_API_KEY，或定位/城市解析失败）"

    lines = []
    if data.get("error"):
        return f"（天气查询失败：{data['error']}）"
    now = data.get("now") or {}
    name = data.get("location_name") or "当前位置"
    lines.append(f"位置：{name}")
    if now:
        lines.append(
            f"当前：{now.get('text')} {now.get('temp')}°C"
            f"（体感 {now.get('feels')}°C），湿度 {now.get('humidity')}%，"
            f"风力 {now.get('wind_scale')} 级"
        )
    if data.get("hours_summary"):
        lines.append(data["hours_summary"])
    for it in data.get("indices") or []:
        if it.get("name"):
            lines.append(f"【{it['name']}】{it.get('category') or ''}：{it.get('text') or ''}")
    return "\n".join(lines)
