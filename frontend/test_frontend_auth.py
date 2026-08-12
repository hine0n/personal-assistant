"""阶段8 · 前端链路联调测试。

与 backend/test.py 的区别：这里全部请求都打 **Vite 开发服务器 (5173)**，
走 vite.config.ts 里的 /api 代理转发到后端，用来验证前端真实使用的路径：

  - REST 代理是否覆盖新增的 /api/v1/auth/*
  - WebSocket 升级请求经代理后能否带上 ?token= 并通过鉴权
  - 未登录 / 令牌失效时后端是否按前端预期返回 401 / 4401

用法：先起后端 8000 与 vite dev 5173，然后
    python test_frontend_auth.py --base http://localhost:5173
"""

import argparse
import asyncio
import json
import sys

import requests
import websockets

PASS, FAIL = [], []


def ok(msg):
    PASS.append(msg)
    print(f"  [PASS] {msg}")


def bad(msg):
    FAIL.append(msg)
    print(f"  [FAIL] {msg}")


USERNAME = "fe_test_user"
PASSWORD = "fe_test_pass_123"


def main(base: str) -> int:
    ws_base = base.replace("http://", "ws://").replace("https://", "wss://")

    print("\n=== 1. 代理连通性 ===")
    try:
        r = requests.get(f"{base}/health", timeout=10)
        # /health 在根路径，不走 /api 代理；Vite 会返回 index.html(200) 或 404。
        # 这一步只用来确认 dev server 活着。
        print(f"  dev server 存活 (GET /health -> {r.status_code})")
    except Exception as e:
        print(f"  [ABORT] 连不上 {base}: {e}")
        return 2

    print("\n=== 2. 注册 / 登录（经 /api 代理）===")
    token, user_id = None, None
    r = requests.post(
        f"{base}/api/v1/auth/login",
        json={"username": USERNAME, "password": PASSWORD},
        timeout=15,
    )
    if r.status_code == 200:
        ok("代理转发 /api/v1/auth/login 成功（账号已存在，直接登录）")
    else:
        r = requests.post(
            f"{base}/api/v1/auth/register",
            json={"username": USERNAME, "password": PASSWORD},
            timeout=15,
        )
        if r.status_code == 200:
            ok("代理转发 /api/v1/auth/register 成功（新建测试账号）")
        else:
            bad(f"注册失败：{r.status_code} {r.text[:200]}")
            return 1

    data = r.json()
    token = data.get("access_token")
    user_id = data.get("user_id")
    if token and user_id:
        ok(f"拿到令牌，user_id={user_id}")
    else:
        bad(f"响应缺少 access_token/user_id：{data}")
        return 1

    auth = {"Authorization": f"Bearer {token}"}

    print("\n=== 3. /auth/me 字段与前端 fetchMe 对齐 ===")
    r = requests.get(f"{base}/api/v1/auth/me", headers=auth, timeout=10)
    if r.status_code == 200:
        me = r.json()
        # 前端 auth.ts 里写的是 data.id ?? data.user_id
        if "id" in me and "username" in me:
            ok(f"/auth/me 返回 id={me['id']} username={me['username']}（前端取值正确）")
        else:
            bad(f"/auth/me 字段不匹配前端预期：{me}")
    else:
        bad(f"/auth/me 失败：{r.status_code} {r.text[:200]}")

    print("\n=== 4. 未登录必须被拒（前端据此跳登录页）===")
    for path in ["/api/v1/memories", "/api/v1/reminders"]:
        r = requests.get(f"{base}{path}", timeout=10)
        if r.status_code == 401:
            ok(f"无令牌访问 {path} -> 401")
        else:
            bad(f"无令牌访问 {path} 返回 {r.status_code}，期望 401")

    print("\n=== 5. 业务接口不再需要 user_id（前端已移除该参数）===")
    r = requests.get(f"{base}/api/v1/memories", headers=auth, timeout=15)
    if r.status_code == 200:
        ok(f"GET /memories 带令牌成功，total={r.json().get('total')}")
    else:
        bad(f"GET /memories 失败：{r.status_code} {r.text[:200]}")

    # 前端 createReminder 只发 {content, fire_at}
    import datetime

    fire_at = (datetime.datetime.now() + datetime.timedelta(minutes=30)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    r = requests.post(
        f"{base}/api/v1/reminders",
        headers=auth,
        json={"content": "阶段8前端联调提醒", "fire_at": fire_at},
        timeout=15,
    )
    if r.status_code in (200, 201):
        rid = r.json().get("id")
        ok(f"POST /reminders 只带 {{content, fire_at}} 成功，id={rid}")
        if rid:
            d = requests.delete(f"{base}/api/v1/reminders/{rid}", headers=auth, timeout=10)
            if d.status_code == 200:
                ok("DELETE /reminders/{id} 无需 user_id 查询参数，成功")
            else:
                bad(f"删除提醒失败：{d.status_code} {d.text[:150]}")
    else:
        bad(f"创建提醒失败：{r.status_code} {r.text[:200]}")

    print("\n=== 6. WebSocket 经 Vite 代理（前端推送通道）===")
    asyncio.run(ws_tests(ws_base, user_id, token))

    print("\n=== 7. 流式聊天经代理（前端 streamChat）===")
    try:
        r = requests.post(
            f"{base}/api/v1/chat/stream",
            headers=auth,
            json={"message": "用一句话介绍你自己", "thread_id": "default"},
            stream=True,
            timeout=90,
        )
        if r.status_code != 200:
            bad(f"/chat/stream 返回 {r.status_code}（前端会报错）")
        else:
            chunks = []
            for c in r.iter_content(chunk_size=None):
                if c:
                    chunks.append(c.decode("utf-8", errors="ignore"))
                if len("".join(chunks)) > 40:
                    break
            body = "".join(chunks)
            r.close()
            if body and "[ERROR]" not in body:
                ok(f"流式聊天经代理正常，首段：{body[:40]!r}")
            else:
                bad(f"流式返回异常：{body[:200]!r}")
    except Exception as e:
        bad(f"/chat/stream 异常：{type(e).__name__}: {e}")

    print("\n" + "=" * 56)
    print(f"PASS {len(PASS)}   FAIL {len(FAIL)}")
    if FAIL:
        for f in FAIL:
            print(f"  - {f}")
    return 1 if FAIL else 0


async def ws_tests(ws_base: str, user_id: str, token: str):
    url = f"{ws_base}/api/v1/ws/{user_id}"

    # 6.1 带正确令牌：应握手成功并收到 connected
    try:
        async with websockets.connect(f"{url}?token={token}", open_timeout=15) as ws:
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
            if msg.get("type") == "connected":
                ok("WS 经代理带 ?token= 握手成功，收到 connected")
            else:
                bad(f"WS 首帧非 connected：{msg}")
    except Exception as e:
        bad(f"WS 带令牌连接失败：{type(e).__name__}: {e}")

    # 6.2 无令牌：应被 4401 关闭（前端据此停止重连并登出）
    try:
        async with websockets.connect(url, open_timeout=15) as ws:
            await asyncio.wait_for(ws.recv(), timeout=10)
            bad("WS 无令牌竟然连上了（前端会误以为已登录）")
    except websockets.exceptions.ConnectionClosed as e:
        if e.code == 4401:
            ok("WS 无令牌被 4401 关闭（前端会停止重连并跳登录）")
        else:
            bad(f"WS 无令牌关闭码为 {e.code}，期望 4401")
    except Exception as e:
        bad(f"WS 无令牌行为异常：{type(e).__name__}: {e}")

    # 6.3 冒充他人：令牌有效但路径 user_id 不同
    try:
        async with websockets.connect(
            f"{ws_base}/api/v1/ws/someone_else?token={token}", open_timeout=15
        ) as ws:
            await asyncio.wait_for(ws.recv(), timeout=10)
            bad("WS 冒充他人竟然连上了")
    except websockets.exceptions.ConnectionClosed as e:
        if e.code == 4401:
            ok("WS 冒充他人被 4401 关闭")
        else:
            bad(f"WS 冒充他人关闭码为 {e.code}，期望 4401")
    except Exception as e:
        bad(f"WS 冒充他人行为异常：{type(e).__name__}: {e}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--base", default="http://localhost:5173")
    a = p.parse_args()
    sys.exit(main(a.base))
