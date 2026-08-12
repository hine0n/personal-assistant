"""快递工具：按手机号聚合查询全平台快递。

设计：适配器模式。``ExpressProvider`` 抽象基类，目前内置两种实现：
- ``MockProvider``：默认，返回假数据，仅用于把整条流程（路由→抓数→回答）跑通。
- ``Kuaidi100Provider``：快递100 企业版「手机号查快递」接口，按 EXPRESS_PROVIDER
  与 key 自动启用。你拿到企业账号的 key/secret 后，把 .env 的
  EXPRESS_PROVIDER 改成 kuaidi100 即可，无需改代码。

``get_provider()`` 按配置返回对应实现；专家节点调用 ``query(phone)``。
"""

from __future__ import annotations

import hashlib
import re
from abc import ABC, abstractmethod
from typing import Optional

import httpx

from ..core.config import settings

PHONE_RE = re.compile(r"1[3-9]\d{9}")


def extract_phone(text: str) -> Optional[str]:
    """从聊天文本里抽出第一个 11 位手机号。"""
    m = PHONE_RE.search(text or "")
    return m.group(0) if m else None


class ExpressProvider(ABC):
    name: str = "base"

    @abstractmethod
    async def query(self, phone: str) -> dict:
        ...


class MockProvider(ExpressProvider):
    name = "mock"

    async def query(self, phone: str) -> dict:
        return {
            "provider": "mock",
            "phone": phone,
            "note": "（演示数据，未接入真实快递接口；在 .env 配置 EXPRESS_PROVIDER=kuaidi100 后即为真实数据）",
            "packages": [
                {
                    "company": "顺丰速运",
                    "num": "SF1234567890",
                    "status": "运输中",
                    "latest": "快件已到达【深圳市南山集散中心】，正发往下一站",
                    "time": "2026-08-11 14:20",
                },
                {
                    "company": "中通快递",
                    "num": "ZT8888888888",
                    "status": "派送中",
                    "latest": "快递员【小王】正在派送，请保持电话畅通",
                    "time": "2026-08-11 09:05",
                },
            ],
        }


class Kuaidi100Provider(ExpressProvider):
    name = "kuaidi100"

    async def query(self, phone: str) -> dict:
        key = settings.EXPRESS_API_KEY
        secret = settings.EXPRESS_API_SECRET
        if not key or not secret:
            raise ValueError("未配置 EXPRESS_API_KEY / EXPRESS_API_SECRET")

        # 签名：按 (key + phone + secret) 拼接后 MD5，转大写
        sign = hashlib.md5(f"{key}{phone}{secret}".encode("utf-8")).hexdigest().upper()
        payload = {
            "key": key,
            "phone": phone,
            "sign": sign,
            "type": 0,  # 0=所有, 1=发件人, 2=收件人, 3=既是发件人也是收件人
        }
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                r = await client.post(
                    settings.EXPRESS_KUAIDI100_PHONE_URL, data=payload
                )
                data = r.json()
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"快递100 请求失败：{type(e).__name__}: {e}")

        if not data.get("result"):
            return {
                "provider": "kuaidi100",
                "phone": phone,
                "packages": [],
                "message": data.get("message") or "查无结果",
            }

        packages = []
        for item in data.get("data") or []:
            details = item.get("details") or []
            latest = details[0] if details else {}
            packages.append(
                {
                    "company": item.get("com") or item.get("company") or "未知",
                    "num": item.get("num"),
                    "status": "查询中",
                    "latest": latest.get("context"),
                    "time": latest.get("time"),
                }
            )
        return {
            "provider": "kuaidi100",
            "phone": phone,
            "packages": packages,
            "message": data.get("message"),
        }


def get_provider() -> ExpressProvider:
    if settings.EXPRESS_PROVIDER == "kuaidi100":
        return Kuaidi100Provider()
    return MockProvider()


def format_express_summary(data: Optional[dict]) -> str:
    """把快递查询结果格式化成给 LLM 的上下文文本。"""
    if not data:
        return "（未能查询快递：未检测到手机号，或数据获取失败）"

    lines = [f"手机号：{data.get('phone')}"]
    if data.get("note"):
        lines.append(data["note"])
    packages = data.get("packages") or []
    if not packages:
        lines.append(f"查询结果：{data.get('message') or '暂无在途快递'}")
        return "\n".join(lines)

    lines.append(f"共 {len(packages)} 个包裹：")
    for i, p in enumerate(packages, 1):
        num = p.get("num") or "?"
        # 单号中间打码，避免完整泄露
        masked = num if len(num) <= 6 else f"{num[:3]}****{num[-4:]}"
        lines.append(
            f"{i}. 【{p.get('company')}】单号 {masked}（{p.get('status') or '查询中'}）\n"
            f"   最新：{p.get('latest')}  ({p.get('time') or '时间未知'})"
        )
    return "\n".join(lines)
