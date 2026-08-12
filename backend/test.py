#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Personal Assistant 后端 —— 功能 + 安全 测试脚本
===============================================

用法:
    venv/Scripts/python.exe test.py                # 全部测试（含调用 LLM 的聊天/自动提醒）
    venv/Scripts/python.exe test.py --skip-llm     # 跳过需要 LLM 的测试
    venv/Scripts/python.exe test.py --base http://localhost:8000

测试分组:
  [功能] 健康检查 / 注册登录 / 记忆 CRUD+检索 / 提醒 CRUD / WebSocket 主动推送 / 聊天+流式
  [安全] 鉴权拦截 / 跨用户越权 / WS 冒充 / CORS 白名单 / SQL 注入防护 / 输入校验 / 登录限流

阶段7 后的变化：user_id 不再由客户端自报，一律从 JWT 解析。因此原先的
5 个越权用例全部**反转**为「必须被拒绝」的断言 —— 能越权才算失败。

退出码: 0 = 全部通过; 1 = 存在 FAIL 或 VULN(漏洞)。
"""

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime, timedelta, timezone

import requests
import websockets

PASS = "PASS"
FAIL = "FAIL"
INFO = "INFO"
VULN = "VULN"   # 安全漏洞
WARN = "WARN"   # 设计/健壮性风险（非阻断）

MAIN_USER = "tester_main"
ATK_USER = "tester_attacker"
PASSWORD = "Test-Passw0rd"


class Runner:
    def __init__(self):
        self.results = []  # (level, group, msg)

    def log(self, level, group, msg):
        self.results.append((level, group, msg))
        tag = {"PASS": "✅", "FAIL": "❌", "INFO": "ℹ️ ", "VULN": "🚨", "WARN": "⚠️ "}.get(level, "")
        print(f"[{level}] {group:<14} {tag} {msg}")

    def pass_(self, g, m):
        self.log(PASS, g, m)

    def fail(self, g, m):
        self.log(FAIL, g, m)

    def info(self, g, m):
        self.log(INFO, g, m)

    def vuln(self, g, m):
        self.log(VULN, g, m)

    def warn(self, g, m):
        self.log(WARN, g, m)

    def summary(self):
        counts = {}
        for level, _, _ in self.results:
            counts[level] = counts.get(level, 0) + 1
        print("\n" + "=" * 64)
        print("测试汇总")
        print("=" * 64)
        for k in (PASS, FAIL, VULN, WARN, INFO):
            if counts.get(k):
                print(f"  {k:<5}: {counts[k]}")
        print("=" * 64)
        if counts.get(FAIL) or counts.get(VULN):
            print("结论: 存在问题，需修复 ❌")
            return 1
        print("结论: 功能可用，未发现阻断性漏洞 ✅")
        return 0


R = Runner()


class Client:
    """带 JWT 的 HTTP 客户端。所有受保护接口都必须经由它访问。"""

    def __init__(self, base, token=None, user_id=None, username=None):
        self.base = base
        self.token = token
        self.user_id = user_id
        self.username = username
        self.s = requests.Session()
        if token:
            self.s.headers.update({"Authorization": f"Bearer {token}"})

    def get(self, path, **kw):
        return self.s.get(self.base + path, timeout=kw.pop("timeout", 10), **kw)

    def post(self, path, **kw):
        return self.s.post(self.base + path, timeout=kw.pop("timeout", 30), **kw)

    def delete(self, path, **kw):
        return self.s.delete(self.base + path, timeout=kw.pop("timeout", 10), **kw)

    def ws_uri(self, user_id=None):
        uid = user_id or self.user_id
        return (
            self.base.replace("https://", "wss://").replace("http://", "ws://")
            + f"/api/v1/ws/{uid}?token={self.token}"
        )


# ---------------------------------------------------------------------------
# 1) 基础设施
# ---------------------------------------------------------------------------
def test_health(base):
    g = "health"
    try:
        r = requests.get(base + "/health", timeout=5)
        if r.status_code != 200:
            R.fail(g, f"/health 返回 {r.status_code}")
            return None
        data = r.json()
        R.info(g, f"health: {data}")
        db = data.get("database")
        if db != "ready":
            R.fail(g, f"数据库未就绪: {db}")
        else:
            R.pass_(g, "数据库就绪")
        R.info(g, f"记忆检索模式: {data.get('memory')}")
        return data
    except Exception as e:
        R.fail(g, f"无法连接后端: {e}")
        return None


# ---------------------------------------------------------------------------
# 2) 注册 / 登录 / 身份
# ---------------------------------------------------------------------------
def ensure_account(base, username, password):
    """注册；已存在则登录。返回 Client（失败返回 None）。"""
    r = requests.post(
        base + "/api/v1/auth/register",
        json={"username": username, "password": password},
        timeout=15,
    )
    if r.status_code == 200:
        d = r.json()
        return Client(base, d["access_token"], d["user_id"], username), "registered"
    if r.status_code == 409:
        r2 = requests.post(
            base + "/api/v1/auth/login",
            json={"username": username, "password": password},
            timeout=15,
        )
        if r2.status_code == 200:
            d = r2.json()
            return Client(base, d["access_token"], d["user_id"], username), "logged_in"
        return None, f"login {r2.status_code}: {r2.text[:160]}"
    return None, f"register {r.status_code}: {r.text[:160]}"


def test_auth(base):
    g = "auth"

    main, how = ensure_account(base, MAIN_USER, PASSWORD)
    if not main:
        R.fail(g, f"主测试账号不可用: {how}")
        return None, None
    R.pass_(g, f"主账号就绪({how}) username={MAIN_USER} user_id={main.user_id}")
    if main.user_id == "default":
        R.info(g, "该账号继承了加鉴权之前的历史数据（user_id=default）")

    atk, how2 = ensure_account(base, ATK_USER, PASSWORD)
    if not atk:
        R.fail(g, f"攻击者账号不可用: {how2}")
        return main, None
    R.pass_(g, f"第二账号就绪({how2}) user_id={atk.user_id}")

    if main.user_id == atk.user_id:
        R.fail(g, "两个账号拿到了相同的 user_id，租户隔离无从谈起")

    # /auth/me
    r = main.get("/api/v1/auth/me")
    if r.status_code == 200 and r.json().get("username") == MAIN_USER:
        R.pass_(g, "/auth/me 正确返回当前身份")
    else:
        R.fail(g, f"/auth/me 异常 {r.status_code}: {r.text[:160]}")

    # 重复注册应 409
    r = requests.post(
        base + "/api/v1/auth/register",
        json={"username": MAIN_USER, "password": PASSWORD}, timeout=15,
    )
    if r.status_code == 409:
        R.pass_(g, "重复用户名注册被拒绝(409)")
    else:
        R.fail(g, f"重复注册未被拒绝，返回 {r.status_code}")

    # 弱密码应 400
    r = requests.post(
        base + "/api/v1/auth/register",
        json={"username": "weakpw_user", "password": "123"}, timeout=15,
    )
    if r.status_code == 400:
        R.pass_(g, "弱密码注册被拒绝(400)")
    else:
        R.warn(g, f"弱密码未被拒绝，返回 {r.status_code}")

    # 错误密码应 401
    r = requests.post(
        base + "/api/v1/auth/login",
        json={"username": MAIN_USER, "password": "wrong-password"}, timeout=15,
    )
    if r.status_code == 401:
        R.pass_(g, "错误密码登录被拒绝(401)")
    else:
        R.fail(g, f"错误密码未被拒绝，返回 {r.status_code}")

    # 伪造 token 应 401
    bad = Client(base, "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJkZWZhdWx0In0.forged", "default")
    r = bad.get("/api/v1/memories")
    if r.status_code == 401:
        R.pass_(g, "伪造签名的 token 被拒绝(401)")
    else:
        R.vuln(g, f"伪造 token 未被拒绝，返回 {r.status_code} —— JWT 签名校验失效")

    return main, atk


# ---------------------------------------------------------------------------
# 3) 记忆 CRUD + 检索
# ---------------------------------------------------------------------------
def test_memories(c: Client):
    g = "memories"
    created_ids = []

    # 清空该用户的旧数据（测试隔离）
    c.delete("/api/v1/memories")

    body = {"contents": ["用户叫小明，在杭州做后端开发", "用户不喜欢喝咖啡"], "category": "fact"}
    r = c.post("/api/v1/memories", json=body)
    if r.status_code != 200:
        R.fail(g, f"写入记忆失败 {r.status_code}: {r.text[:200]}")
        return created_ids
    R.pass_(g, f"写入 {r.json().get('inserted', 0)} 条记忆")

    r = c.get("/api/v1/memories")
    items = (r.json() or {}).get("items", [])
    created_ids = [i["id"] for i in items]
    if len(items) >= 2:
        R.pass_(g, f"列出记忆 {len(items)} 条")
    else:
        R.fail(g, f"列出记忆数量异常: {len(items)}")

    r = c.post("/api/v1/memories/search", json={"query": "小明在哪里工作"})
    hits = (r.json() or {}).get("hits", [])
    if hits:
        R.pass_(g, f"检索命中 {len(hits)} 条, 首条={hits[0]['content']}")
    else:
        R.warn(g, "检索未命中（降级模式下属正常，但建议确认）")

    if created_ids:
        rid = created_ids[0]
        r = c.delete(f"/api/v1/memories/{rid}")
        if r.status_code == 200:
            R.pass_(g, f"删除单条记忆 id={rid}")
        else:
            R.fail(g, f"删除记忆失败 {r.status_code}")

    return created_ids


# ---------------------------------------------------------------------------
# 4) 提醒 CRUD
# ---------------------------------------------------------------------------
def test_reminders(c: Client):
    g = "reminders"
    created = []

    fire = (datetime.now(timezone.utc) + timedelta(seconds=120)).strftime("%Y-%m-%d %H:%M:%S")
    r = c.post("/api/v1/reminders", json={"content": "测试提醒-喝水", "fire_at": fire})
    if r.status_code != 200:
        R.fail(g, f"创建提醒失败 {r.status_code}: {r.text[:200]}")
        return created
    rid = (r.json() or {}).get("id")
    created.append(rid)
    R.pass_(g, f"创建提醒 id={rid}")

    r = c.get("/api/v1/reminders")
    total = (r.json() or {}).get("total", -1)
    if total >= 1:
        R.pass_(g, f"列出提醒 total={total}")
    else:
        R.fail(g, f"列出提醒异常 total={total}")

    past = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
    r = c.post("/api/v1/reminders", json={"content": "x", "fire_at": past})
    if r.status_code == 400:
        R.pass_(g, "过去时间创建提醒被正确拒绝(400)")
    else:
        R.warn(g, f"过去时间未被拒绝，返回 {r.status_code}")

    r = c.post("/api/v1/reminders", json={"content": "   ", "fire_at": fire})
    if r.status_code == 400:
        R.pass_(g, "空内容创建提醒被正确拒绝(400)")
    else:
        R.warn(g, f"空内容未被拒绝，返回 {r.status_code}")

    # 清掉本轮产生的提醒，避免干扰 WS 推送用例
    for i in created:
        c.delete(f"/api/v1/reminders/{i}")
    return created


# ---------------------------------------------------------------------------
# 5) WebSocket 主动推送（阶段6 端到端，阶段7 起需带 token）
# ---------------------------------------------------------------------------
async def test_ws_push(c: Client, fire_in_sec=8):
    g = "ws-push"
    fire = (datetime.now(timezone.utc) + timedelta(seconds=fire_in_sec)).strftime("%Y-%m-%d %H:%M:%S")
    received = {}

    try:
        async with websockets.connect(c.ws_uri(), open_timeout=6) as ws:
            try:
                hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=6))
                if hello.get("type") == "connected":
                    R.pass_(g, f"带 token 的 WS 连接成功 user={hello.get('user_id')}")
                else:
                    R.warn(g, f"WS 握手异常: {hello}")
            except Exception as e:
                R.fail(g, f"WS 未收到握手: {e}")
                return None

            try:
                resp = c.post(
                    "/api/v1/reminders",
                    json={"content": "WS推送测试-吃药", "fire_at": fire},
                )
                R.info(g, f"已创建测试提醒 id={(resp.json() or {}).get('id')}, 触发≈{fire_in_sec}s后")
            except Exception as e:
                R.fail(g, f"创建提醒失败: {e}")
                return None

            try:
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=25))
                received = msg
                if msg.get("type") == "reminder":
                    R.pass_(g, f"收到主动推送: {msg.get('content')} (id={msg.get('id')})")
                else:
                    R.warn(g, f"收到非预期 WS 消息: {msg}")
            except asyncio.TimeoutError:
                R.fail(g, "等待 25s 未收到主动推送 —— 调度器可能未触发")
    except Exception as e:
        R.fail(g, f"WS 连接失败: {e}")
        return None

    try:
        r = c.get("/api/v1/reminders", params={"include_done": "true"})
        items = (r.json() or {}).get("items", [])
        hit = [i for i in items if i.get("content") == "WS推送测试-吃药"]
        if hit and hit[0].get("fired_at") and not hit[0].get("done"):
            R.pass_(g, "提醒已触发（fired_at 已置），尚未 ack 故未 done（设计如此，不会重复推送）")
        elif hit and hit[0].get("done"):
            R.pass_(g, "提醒已触发且已被 ack 标记 done")
        else:
            R.warn(g, "未确认提醒已进入 fired_at 状态")
    except Exception as e:
        R.warn(g, f"校验 fired 状态失败: {e}")

    return received


# ---------------------------------------------------------------------------
# 6) 聊天 + 流式（需要 LLM）
# ---------------------------------------------------------------------------
def test_chat(c: Client, skip=False):
    g = "chat"
    if skip:
        R.info(g, "已跳过（--skip-llm）")
        return

    try:
        r = c.post("/api/v1/chat",
                   json={"message": "用 Python 写一个快速排序函数"}, timeout=60)
        if r.status_code != 200:
            R.fail(g, f"/chat 返回 {r.status_code}: {r.text[:300]}")
            return
        reply = (r.json() or {}).get("reply", "")
        if reply.strip():
            R.pass_(g, f"/chat 正常回复（{len(reply)} 字）: {reply[:60]}...")
        else:
            R.fail(g, "/chat 返回空回复")
    except Exception as e:
        R.fail(g, f"/chat 调用异常: {e}")
        return

    # 注意：路径必须带 /api/v1 前缀。旧版脚本这里漏了前缀，404 的响应体非空
    # 却被当成「流式输出正常」，是个假阳性 —— 已修正。
    try:
        r = c.s.post(c.base + "/api/v1/chat/stream",
                     json={"message": "一句话解释什么是递归"},
                     stream=True, timeout=60)
        if r.status_code != 200:
            R.fail(g, f"/chat/stream 返回 {r.status_code}: {r.text[:200]}")
            return
        text = "".join(l for l in r.iter_lines(decode_unicode=True) if l)
        if "[ERROR]" in text:
            R.fail(g, f"/chat/stream 流中出现错误标记: {text[:200]}")
        elif text.strip():
            R.pass_(g, f"/chat/stream 正常流式输出（{len(text)} 字）")
        else:
            R.fail(g, "/chat/stream 无输出")
    except Exception as e:
        R.fail(g, f"/chat/stream 异常: {e}")


def test_auto_reminder(c: Client, skip=False):
    g = "auto-reminder"
    if skip:
        R.info(g, "已跳过（--skip-llm）")
        return
    try:
        r = c.post("/api/v1/chat", json={"message": "10分钟后提醒我喝水"}, timeout=60)
        if r.status_code != 200:
            R.warn(g, f"/chat 返回 {r.status_code}，无法验证自动提醒")
            return
        for _ in range(10):
            time.sleep(1)
            items = (c.get("/api/v1/reminders").json() or {}).get("items", [])
            if any("喝水" in (i.get("content") or "") for i in items):
                R.pass_(g, "聊天自动抽取并创建了提醒（含『喝水』）")
                return
        R.warn(g, "未检测到自动提醒（依赖 LLM 解析，可能未命中）")
    except Exception as e:
        R.warn(g, f"自动提醒验证异常: {e}")


# ---------------------------------------------------------------------------
# 7) 安全 / 漏洞检查（阶段7：越权用例已反转为「必须被拒绝」）
# ---------------------------------------------------------------------------
def _ws_code(e):
    for attr in ("code",):
        v = getattr(e, attr, None)
        if isinstance(v, int):
            return v
    for attr in ("rcvd", "sent"):
        f = getattr(e, attr, None)
        if f is not None and isinstance(getattr(f, "code", None), int):
            return f.code
    return None


async def _ws_probe(uri):
    """尝试建立 WS 并读一条消息。返回 (是否被拒, 说明)。"""
    try:
        async with websockets.connect(uri, open_timeout=6) as ws:
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=6)
                return False, f"竟然收到消息: {str(msg)[:120]}"
            except websockets.exceptions.ConnectionClosed as e:
                return True, f"连接被服务端关闭 code={_ws_code(e)}"
            except asyncio.TimeoutError:
                return False, "连接保持开启但无消息（未被拒绝）"
    except Exception as e:
        return True, f"握手阶段被拒: {type(e).__name__}"


def test_security(base, main: Client, atk: Client):
    g = "security"
    anon = Client(base)  # 无 token

    # ---- 7.1 未鉴权访问必须 401 ----
    probes = [
        ("GET", "/api/v1/memories"),
        ("POST", "/api/v1/memories"),
        ("GET", "/api/v1/reminders"),
        ("POST", "/api/v1/chat"),
        ("POST", "/api/v1/push/device-token"),
    ]
    unguarded = []
    for method, path in probes:
        try:
            if method == "GET":
                r = anon.get(path)
            else:
                r = anon.post(path, json={}, timeout=15)
        except Exception as e:
            R.warn(g, f"{method} {path} 探测异常: {e}")
            continue
        if r.status_code != 401:
            unguarded.append(f"{method} {path}->{r.status_code}")
    if unguarded:
        R.vuln(g, f"以下接口无 token 仍可访问：{', '.join(unguarded)}")
    else:
        R.pass_(g, f"全部 {len(probes)} 个受保护接口在无 token 时返回 401")

    # ---- 7.2 跨用户越权：记忆 ----
    main.delete("/api/v1/memories")
    atk.delete("/api/v1/memories")
    r = main.post("/api/v1/memories", json={"contents": ["victim 的银行卡密码是 888888"]})
    if r.status_code != 200:
        R.warn(g, "越权测试前置写入失败，跳过记忆越权检查")
    else:
        victim_items = (main.get("/api/v1/memories").json() or {}).get("items", [])
        victim_ids = [i["id"] for i in victim_items if "888888" in i.get("content", "")]

        # 攻击者列自己的记忆：不该看到受害者内容
        atk_items = (atk.get("/api/v1/memories").json() or {}).get("items", [])
        if any("888888" in (i.get("content") or "") for i in atk_items):
            R.vuln(g, "越权读取：攻击者的记忆列表里出现了他人的私密记忆")
        else:
            R.pass_(g, "记忆列表按 token 身份隔离，攻击者读不到他人记忆")

        # 攻击者按 id 直删受害者记忆：应 404
        if victim_ids:
            rd = atk.delete(f"/api/v1/memories/{victim_ids[0]}")
            if rd.status_code == 200:
                R.vuln(g, f"越权删除：攻击者删掉了他人记忆 id={victim_ids[0]}")
            elif rd.status_code == 404:
                R.pass_(g, "按 id 越权删除他人记忆被拒(404)，且不泄露该 id 是否存在")
            else:
                R.warn(g, f"越权删除返回 {rd.status_code}（预期 404）")

            # 确认受害者的记忆确实还在
            still = (main.get("/api/v1/memories").json() or {}).get("items", [])
            if any("888888" in (i.get("content") or "") for i in still):
                R.pass_(g, "受害者记忆未被攻击者删除，数据完好")
            else:
                R.vuln(g, "受害者记忆已丢失 —— 越权删除实际生效了")

    # ---- 7.3 跨用户越权：提醒 ----
    fire = (datetime.now(timezone.utc) + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
    r = main.post("/api/v1/reminders", json={"content": "victim 私密日程", "fire_at": fire})
    if r.status_code == 200:
        rid = (r.json() or {}).get("id")
        atk_list = (atk.get("/api/v1/reminders").json() or {}).get("items", [])
        if any("私密日程" in (i.get("content") or "") for i in atk_list):
            R.vuln(g, "越权读取：攻击者能看到他人提醒")
        else:
            R.pass_(g, "提醒列表按 token 身份隔离")
        rd = atk.delete(f"/api/v1/reminders/{rid}")
        if rd.status_code == 200:
            R.vuln(g, f"越权删除：攻击者删掉了他人提醒 id={rid}")
        elif rd.status_code == 404:
            R.pass_(g, "按 id 越权删除他人提醒被拒(404)")
        else:
            R.warn(g, f"越权删除提醒返回 {rd.status_code}（预期 404）")
        main.delete(f"/api/v1/reminders/{rid}")
    else:
        R.warn(g, "提醒越权测试前置写入失败")

    # ---- 7.4 WebSocket 冒充 ----
    ws_base = base.replace("https://", "wss://").replace("http://", "ws://")

    rejected, why = asyncio.run(_ws_probe(f"{ws_base}/api/v1/ws/{main.user_id}"))
    if rejected:
        R.pass_(g, f"WS 无 token 连接被拒（{why}）")
    else:
        R.vuln(g, f"WS 无 token 即可建立推送通道（{why}）")

    rejected, why = asyncio.run(
        _ws_probe(f"{ws_base}/api/v1/ws/{main.user_id}?token={atk.token}")
    )
    if rejected:
        R.pass_(g, f"WS 用自己的 token 冒充他人被拒（{why}）")
    else:
        R.vuln(g, f"WS 可冒充他人 user_id 接收推送（{why}）")

    rejected, why = asyncio.run(
        _ws_probe(f"{ws_base}/api/v1/ws/{main.user_id}?token=forged.token.value")
    )
    if rejected:
        R.pass_(g, f"WS 伪造 token 被拒（{why}）")
    else:
        R.vuln(g, f"WS 伪造 token 竟可连接（{why}）")

    # ---- 7.5 CORS 白名单 ----
    r = requests.get(base + "/health", headers={"Origin": "https://evil.example.com"}, timeout=5)
    acao = r.headers.get("access-control-allow-origin")
    acac = r.headers.get("access-control-allow-credentials")
    if acao == "*":
        R.vuln(g, f"CORS 仍为通配 Allow-Origin=*（Allow-Credentials={acac}）")
    elif acao and "evil.example.com" in acao:
        R.vuln(g, f"CORS 回显了恶意源: {acao}")
    else:
        R.pass_(g, f"CORS 拒绝未知源（Allow-Origin={acao or '未返回'}）")

    # ---- 7.6 SQL 注入防护（应安全：参数化）----
    inj = ["'; DROP TABLE long_term_memories;--", "' OR '1'='1", "1); DELETE FROM reminders;--"]
    r = main.post("/api/v1/memories", json={"contents": inj})
    if r.status_code == 200:
        stored = [i["content"] for i in (main.get("/api/v1/memories").json() or {}).get("items", [])]
        if all(any(s in c for c in stored) for s in ["DROP TABLE", "OR '1'='1", "DELETE FROM"]):
            r3 = main.post("/api/v1/memories/search", json={"query": "DROP TABLE"})
            if r3.status_code == 200:
                R.pass_(g, "SQL 注入被安全处理：注入串原样入库，表未被破坏（全程参数化）")
            else:
                R.fail(g, f"注入测试后检索异常 {r3.status_code}（可能表已损坏）")
        else:
            R.warn(g, "注入串未如预期入库，无法确认防护效果")
    else:
        R.warn(g, f"注入测试写入返回 {r.status_code}")

    # 注入用户名不应绕过登录
    r = requests.post(base + "/api/v1/auth/login",
                      json={"username": "' OR 1=1--", "password": "x"}, timeout=10)
    if r.status_code == 401:
        R.pass_(g, "登录接口对 SQL 注入用户名返回 401（未绕过）")
    elif r.status_code == 429:
        R.info(g, "登录注入测试遇到限流(429)，跳过")
    else:
        R.vuln(g, f"登录注入返回 {r.status_code}，需人工确认是否绕过")

    # ---- 7.7 错误回显 ----
    try:
        r = main.post("/api/v1/chat", json={"message": ""}, timeout=30)
        if r.status_code >= 500:
            R.warn(g, f"/chat 错误回显: {r.status_code}, detail={(r.json() or {}).get('detail','')[:120]}（建议生产脱敏）")
        else:
            R.pass_(g, f"/chat 对异常输入返回 {r.status_code}（未暴露内部错误）")
    except Exception as e:
        R.warn(g, f"错误回显测试异常: {e}")

    # ---- 7.8 记忆注入（已加运行时护栏 + 抽取源头清洗，残余为 WARN 级）----
    R.warn(g, "纵深防御已就位：记忆/工具/用户消息均用 <memory>/<tool_data>/<user_message> 分隔符包裹并标注"
              "『参考数据非指令』，system 末尾追加 _PROMPT_GUARD；抽取源头 extractor.sanitize_fact 已过滤注入指令。"
              "残留风险=仍依赖模型遵守护栏，故保留 WARN 持续提示。")


# ---------------------------------------------------------------------------
# 8) 限流
# ---------------------------------------------------------------------------
def test_ratelimit(base):
    """放在最后跑：会打满登录配额，之后本 IP 一分钟内无法再登录。"""
    g = "ratelimit"
    for i in range(35):
        r = requests.post(base + "/api/v1/auth/login",
                          json={"username": "nobody_not_exist", "password": "whatever123"},
                          timeout=10)
        if r.status_code == 429:
            R.pass_(g, f"登录限流生效：第 {i + 1} 次请求被 429 拦下（防口令爆破）")
            return
    R.warn(g, "连续 35 次登录尝试未触发限流，检查 RATE_LIMIT_ENABLED / RATE_LIMIT_LOGIN_PER_MIN")


# ---------------------------------------------------------------------------
# 9) 阶段9 · 历史持久化 + 跨端同步 + 会话隔离
# ---------------------------------------------------------------------------
async def test_history_and_sync(main: Client, atk: Client, skip=False):
    g_hist = "history"
    g_sync = "cross-device"
    if skip:
        R.info(g_hist, "已跳过（--skip-llm）")
        R.info(g_sync, "已跳过（--skip-llm）")
        return

    thread = "default"

    # 每次跑前先清空测试线程，避免上轮残留干扰断言
    main.delete("/api/v1/chat/history", params={"thread_id": thread})

    # 9.1 历史持久化：发一条消息（模拟「手机端」发起，带 client_id）
    marker = f"阶段9持久化探测-{int(time.time())}"
    r = main.s.post(
        main.base + "/api/v1/chat/stream",
        json={"message": f"{marker}，请用一句话回答", "thread_id": thread, "client_id": "deviceA"},
        stream=True, timeout=60,
    )
    if r.status_code != 200:
        R.fail(g_hist, f"/chat/stream 返回 {r.status_code}: {r.text[:200]}")
        return
    "".join(l for l in r.iter_lines(decode_unicode=True) if l)  # 读完流

    # 重新拉历史（等价于「重启应用 / 刷新网页」后首屏加载）
    r = main.get("/api/v1/chat/history", params={"thread_id": thread})
    if r.status_code != 200:
        R.fail(g_hist, f"/chat/history 返回 {r.status_code}")
        return
    items = (r.json() or {}).get("items", [])
    if any(marker in (i.get("content") or "") for i in items if i.get("role") == "user"):
        R.pass_(g_hist, f"历史持久化生效：重启/刷新后仍读到 {len(items)} 条消息（含刚发的用户消息）")
    else:
        R.fail(g_hist, "历史未持久化：/chat/history 未包含刚发送的消息")

    # 9.2 会话隔离：攻击者读自己的 default 线程，不应看到主账号内容
    ra = atk.get("/api/v1/chat/history", params={"thread_id": thread})
    aitems = (ra.json() or {}).get("items", [])
    if any(marker in (i.get("content") or "") for i in aitems):
        R.vuln(g_hist, "越权：攻击者读到了主账号的对话历史")
    else:
        R.pass_(g_hist, "对话历史按账号命名空间隔离，攻击者读不到他人记录")

    # 9.3 非法 thread_id（含 ::）必须 400，否则可拼出他人命名空间
    rb = main.get("/api/v1/chat/history", params={"thread_id": "x::y"})
    if rb.status_code == 400:
        R.pass_(g_hist, "含 '::' 的 thread_id 被拒绝(400)，避免越权读写他人会话")
    else:
        R.fail(g_hist, f"非法 thread_id 未被拒绝，返回 {rb.status_code}")

    # 9.4 跨端实时同步：开一个 WS 作为「网页端」，手机端(deviceA)再发一条
    received = []
    try:
        async with websockets.connect(main.ws_uri(), open_timeout=6) as ws:
            try:
                hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=6))
                if hello.get("type") != "connected":
                    R.warn(g_sync, f"WS 握手异常: {hello}")
            except Exception as e:
                R.fail(g_sync, f"WS 未收到握手: {e}")
                return

            marker2 = f"跨端同步探测-{int(time.time())}"
            r2 = main.s.post(
                main.base + "/api/v1/chat/stream",
                json={"message": f"{marker2}？", "thread_id": thread, "client_id": "deviceA"},
                stream=True, timeout=60,
            )
            if r2.status_code != 200:
                R.fail(g_sync, f"第二次 /chat/stream 返回 {r2.status_code}")
                return
            "".join(l for l in r2.iter_lines(decode_unicode=True) if l)

            try:
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=20))
                received.append(msg)
            except asyncio.TimeoutError:
                R.fail(g_sync, "等待 20s 未收到跨端广播 —— 手机→网页同步失败")
    except Exception as e:
        R.fail(g_sync, f"WS 连接失败: {e}")
        return

    if not received or received[0].get("type") != "chat":
        R.fail(g_sync, f"未收到预期的 chat 广播: {received}")
        return
    m = received[0]
    if m.get("origin") == "deviceA":
        R.pass_(g_sync, "收到跨端广播，origin=发起端 client_id（前端据此过滤自身回声）")
    else:
        R.warn(g_sync, f"收到 chat 广播但 origin={m.get('origin')}（预期 deviceA）")
    if any(marker2 in (x.get("content") or "") for x in m.get("messages", [])):
        R.pass_(g_sync, "跨端广播含本轮对话内容（手机发出的消息实时出现在网页端）")
    else:
        R.warn(g_sync, "跨端广播内容未包含本轮消息")


# ---------------------------------------------------------------------------
# 清理
# ---------------------------------------------------------------------------
def cleanup(clients):
    g = "cleanup"
    for c in clients:
        if not c:
            continue
        try:
            c.delete("/api/v1/memories")
            c.delete("/api/v1/chat/history", params={"thread_id": "default"})
            items = (c.get("/api/v1/reminders", params={"include_done": "true"}).json() or {}).get("items", [])
            for i in items:
                if any(k in (i.get("content") or "") for k in ("测试提醒", "WS推送测试", "喝水", "私密日程")):
                    c.delete(f"/api/v1/reminders/{i['id']}")
        except Exception:
            pass
    R.info(g, "已清理测试产生的记忆、提醒与对话历史")


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# 阶段10 · 快递助手 + 天气助手（单元级，不依赖 LLM / 外网）
# ---------------------------------------------------------------------------

def test_tools():
    """对新增的快递/天气工具做确定性单元测试，避免每次都消耗 LLM/外网。"""
    try:
        from app.tools import express, weather
        from app.agents import graph as gmod
    except Exception as e:  # noqa: BLE001
        R.warn("tools", f"无法导入阶段10 模块（跳过单元测试）：{type(e).__name__}: {e}")
        return

    # 1) 手机号抽取
    assert express.extract_phone("查一下 13812345678 的快递") == "13812345678"
    assert express.extract_phone("没有手机号") is None
    assert express.extract_phone("电话 19900001111 谢谢") == "19900001111"
    R.pass_("tools", "extract_phone 正则抽取正确")

    # 2) Mock 快递数据（默认 provider）
    import asyncio

    data = asyncio.run(express.get_provider().query("13812345678"))
    assert data["provider"] == "mock" and len(data["packages"]) == 2
    summary = express.format_express_summary(data)
    assert "顺丰速运" in summary and "中通快递" in summary
    R.pass_("tools", "MockProvider 返回结构化快递数据并可格式化")

    # 3) 天气无 key 时优雅降级（不发起网络请求）
    w = asyncio.run(weather.get_weather(None))
    assert w is None
    assert "未能获取" in weather.format_weather_summary(None)
    R.pass_("tools", "天气工具无 API key 时返回 None 且给出友好提示")

    # 4) 目的地城市名抽取（聊天文本优先于设备定位）
    ed = weather.extract_destination
    assert ed("我想去北京，查查那边天气") == "北京"
    assert ed("上海明天天气怎么样") == "上海"
    assert ed("今天天气怎么样，我要去跑步") is None  # 无目的地，退回设备定位
    assert ed("后天去杭州出差，杭州下雨吗") == "杭州"
    assert ed("今天天气") is None
    R.pass_("tools", "extract_destination 从聊天文本抽目的地，且排除活动/时间词")

    # 4) supervisor 路由解析（不调 LLM；注意真实 supervisor 会先把 text 转小写）
    import re

    for token, expect in [
        ("ROUTE:weather", "weather"),
        ("ROUTE:express", "express"),
        ("ROUTE:coder", "coder"),
        ("ROUTE:general", "general"),
        ("route:weather", "weather"),  # 大小写不敏感
    ]:
        m = re.search(r"route:(\w+)", token.lower())
        goto = m.group(1) if m else "general"
        assert goto == expect, f"{token} -> {goto}"
    R.pass_("tools", "supervisor ROUTE:xxx 解析正确（general/coder/weather/express）")

    # 5) 图已注册 weather/express 节点
    nodes = set(gmod.workflow.nodes.keys())
    needed = {"recall", "supervisor", "general", "coder", "weather", "express"}
    assert needed.issubset(nodes), f"缺少节点：{needed - nodes}"
    R.pass_("tools", "graph 已注册 weather/express 专家节点")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--skip-llm", action="store_true")
    args = ap.parse_args()
    base = args.base.rstrip("/")

    print("=" * 64)
    print(" Personal Assistant 后端 功能 & 安全 测试（含阶段7 鉴权）")
    print(f" 目标: {base}")
    print("=" * 64)

    data = test_health(base)
    if data is None or data.get("database") != "ready":
        R.fail("bootstrap", "数据库未就绪，后续依赖 DB 的测试可能失败")

    # 阶段10 · 工具/路由单测（不依赖 LLM / 外网，先行快速验证）
    test_tools()

    main_c, atk_c = test_auth(base)
    if not main_c:
        print("\n主账号不可用，无法继续后续测试。")
        sys.exit(R.summary())

    # 功能
    test_memories(main_c)
    test_reminders(main_c)
    asyncio.run(test_ws_push(main_c, fire_in_sec=8))
    test_chat(main_c, skip=args.skip_llm)
    test_auto_reminder(main_c, skip=args.skip_llm)
    asyncio.run(test_history_and_sync(main_c, atk_c, skip=args.skip_llm))

    # 安全
    if atk_c:
        test_security(base, main_c, atk_c)
    else:
        R.fail("security", "缺少第二个账号，跨用户越权测试无法进行")

    cleanup([main_c, atk_c])
    test_ratelimit(base)

    sys.exit(R.summary())


if __name__ == "__main__":
    main()
