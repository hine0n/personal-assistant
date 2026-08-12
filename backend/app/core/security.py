"""阶段7 · 鉴权基础设施：密码哈希、JWT 签发/校验、FastAPI 依赖。

设计取舍：
- 密码哈希用标准库 ``hashlib.pbkdf2_hmac``（sha256, 20 万轮）。
  不引 bcrypt/argon2 是刻意的：省掉一个需要编译的依赖，也避开 bcrypt
  「超过 72 字节静默截断」的经典坑。对个人自部署的强度完全够用。
- JWT 用 HS256 对称签名，自包含、不需要额外的会话存储。

对外只暴露四个东西：
    hash_password / verify_password  —— 存与验密码
    create_access_token              —— 登录成功后签发
    get_current_user                 —— HTTP 路由依赖，解析出可信 user_id
    resolve_ws_user                  —— WebSocket 握手用（不抛异常，返回 None）
"""

import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from fastapi import Header, HTTPException, status

from .config import settings

_ALGORITHM = "HS256"
_PBKDF2_ROUNDS = 200_000

# 未配置 JWT_SECRET 时用进程内随机密钥：能跑，但重启即失效。
# 故意不用固定的默认值 —— 那种「示例密钥」一旦被带到公网就等于没有鉴权。
_RUNTIME_SECRET = secrets.token_urlsafe(48)
_warned = False


def _secret() -> str:
    global _warned
    if settings.JWT_SECRET:
        return settings.JWT_SECRET
    if not _warned:
        print(
            "⚠️  未配置 JWT_SECRET，本次启动使用随机密钥（重启后所有登录态失效）。\n"
            '    正式使用请在 backend/.env 写入：JWT_SECRET=<python -c "import secrets;'
            ' print(secrets.token_urlsafe(48))" 的输出>'
        )
        _warned = True
    return _RUNTIME_SECRET


# --------------------------------------------------------------------------
# 密码
# --------------------------------------------------------------------------

def hash_password(password: str) -> str:
    """返回 ``pbkdf2_sha256$轮数$salt$hash`` 格式的字符串，可直接入库。"""
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ROUNDS)
    return "pbkdf2_sha256${}${}${}".format(
        _PBKDF2_ROUNDS,
        base64.b64encode(salt).decode(),
        base64.b64encode(dk).decode(),
    )


def verify_password(password: str, stored: str) -> bool:
    """校验明文密码与库中哈希是否匹配。任何格式异常一律判定失败。"""
    try:
        algo, rounds_s, salt_b64, hash_b64 = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt, int(rounds_s)
        )
        # 定长比较，避免时序侧信道
        return hmac.compare_digest(dk, expected)
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------------------
# JWT
# --------------------------------------------------------------------------

def create_access_token(user_id: str, expires_minutes: Optional[int] = None) -> str:
    now = datetime.now(timezone.utc)
    exp = now + timedelta(minutes=expires_minutes or settings.JWT_EXPIRE_MINUTES)
    payload = {"sub": user_id, "iat": int(now.timestamp()), "exp": int(exp.timestamp())}
    return jwt.encode(payload, _secret(), algorithm=_ALGORITHM)


def decode_access_token(token: str) -> Optional[str]:
    """解出 token 里的 user_id。无效/过期/签名不符一律返回 None（不抛异常）。"""
    try:
        payload = jwt.decode(token, _secret(), algorithms=[_ALGORITHM])
    except Exception:  # noqa: BLE001  过期、签名错、格式错都归为无效
        return None
    sub = payload.get("sub")
    return sub if isinstance(sub, str) and sub else None


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


# --------------------------------------------------------------------------
# FastAPI 依赖
# --------------------------------------------------------------------------

async def get_current_user(authorization: Optional[str] = Header(None)) -> str:
    """从 ``Authorization: Bearer <token>`` 解析出可信的 user_id。

    这是整个鉴权体系的关键：业务路由不再接收客户端自报的 user_id，
    一律由此依赖注入。数据层原有的 ``WHERE user_id = %s`` 隔离逻辑
    因此自动变成真正的越权防线。
    """
    if not authorization:
        raise _unauthorized("缺少 Authorization 请求头")
    parts = authorization.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise _unauthorized("Authorization 格式应为 'Bearer <token>'")
    user_id = decode_access_token(parts[1])
    if not user_id:
        raise _unauthorized("令牌无效或已过期")
    return user_id


def resolve_ws_user(token: Optional[str]) -> Optional[str]:
    """WebSocket 专用：握手阶段没有标准的 401，故返回 None 由调用方 close()。"""
    if not token:
        return None
    return decode_access_token(token)
