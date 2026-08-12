"""阶段7 · 认证接口。

- POST /api/v1/auth/register   注册（可通过 ALLOW_REGISTRATION 关闭）
- POST /api/v1/auth/login      登录，返回 JWT
- GET  /api/v1/auth/me         查看当前登录身份（用于前端校验 token 是否还有效）

注册与登录都按 IP 限流，防口令爆破。
"""

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from ...core import auth_store
from ...core.config import settings
from ...core.ratelimit import limit_login
from ...core.security import create_access_token, get_current_user

router = APIRouter()


class Credentials(BaseModel):
    username: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    username: str


@router.post("/auth/register", response_model=TokenResponse, dependencies=[Depends(limit_login)])
async def register(body: Credentials):
    if not settings.ALLOW_REGISTRATION:
        raise HTTPException(status_code=403, detail="注册已关闭")
    username = body.username.strip()
    err = auth_store.validate_credentials(username, body.password)
    if err:
        raise HTTPException(status_code=400, detail=err)
    try:
        user = await auth_store.create_user(username, body.password)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except Exception as e:  # noqa: BLE001  数据库不可用等
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")
    # 注册后直接给 token，省掉一次登录往返
    return TokenResponse(
        access_token=create_access_token(user["id"]),
        user_id=user["id"],
        username=user["username"],
    )


@router.post("/auth/login", response_model=TokenResponse, dependencies=[Depends(limit_login)])
async def login(body: Credentials):
    username = body.username.strip()
    try:
        user_id = await auth_store.authenticate(username, body.password)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")
    if not user_id:
        # 刻意不区分「用户名不存在」与「密码错误」，避免账号枚举
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="用户名或密码错误"
        )
    return TokenResponse(
        access_token=create_access_token(user_id), user_id=user_id, username=username
    )


@router.get("/auth/me")
async def me(user_id: str = Depends(get_current_user)):
    user = await auth_store.get_user_by_id(user_id)
    if not user:
        # token 有效但账号已被删除
        raise HTTPException(status_code=401, detail="账号不存在")
    return user
