import asyncio
import sys

# Windows 上 asyncio 默认 ProactorEventLoop，psycopg 异步模式不支持；
# 必须改用 SelectorEventLoop，否则连接池会报
# "Psycopg cannot use the 'ProactorEventLoop' to run in async mode"。
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    # uvicorn 在 Windows 上硬编码使用 ProactorEventLoop（uvicorn/loops/asyncio.py），
    # 需要覆盖其 loop 工厂，让服务器主循环也用 SelectorEventLoop。
    import uvicorn.loops.asyncio as _uvicorn_asyncio

    def _selector_loop_factory(use_subprocess: bool = False) -> type[asyncio.AbstractEventLoop]:
        # 返回类（可调用），uvicorn 会自行实例化；不要返回实例
        return asyncio.SelectorEventLoop

    _uvicorn_asyncio.asyncio_loop_factory = _selector_loop_factory

from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response
from .core.database import init_db, close_db
from .core import database
from .core.config import settings
from .api.v1 import auth, chat, memories, push
from .push.scheduler import start_scheduler


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 在应用启动时初始化数据库，而不是在模块导入期。
    # 这样 import app.main 不会强依赖数据库，启动失败也能在日志里看清原因。
    await init_db()
    # 阶段6：启动定时推送调度器（数据库不可用时内部会自动跳过本轮）
    scheduler_task = None
    if settings.PUSH_ENABLED:
        scheduler_task = start_scheduler()
    yield
    # 关闭时取消调度器、释放连接池，避免进程退出时的协程/析构告警。
    if scheduler_task is not None:
        scheduler_task.cancel()
    await close_db()


app = FastAPI(title="Personal Assistant Backend", lifespan=lifespan)

# 跨域处理：回显请求里的 Origin（本地个人应用使用）。
# 阶段7 曾用固定白名单（https://localhost / capacitor://localhost），但 Capacitor
# 真机 WebView 实际发出的 Origin 受 androidScheme 等配置影响，手动同步资源时容易
# 不同步，导致登录/注册被 CORS 预检拦成 "Failed to fetch"。回显 Origin 可覆盖
# http://localhost / https://localhost / capacitor://localhost 等所有可能值。
# 注意：这会让任意网站在携带用户凭证时调用本接口（CSRF 风险），仅适合本地/局域网
# 自用的场景；正式公网部署应改回固定白名单。
class AllowOriginMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        origin = request.headers.get("origin")
        if request.method == "OPTIONS":
            # 预检：直接放行，不进入路由
            if not origin:
                return Response(status_code=204)
            return Response(
                status_code=204,
                headers={
                    "access-control-allow-origin": origin,
                    "access-control-allow-credentials": "true",
                    "access-control-allow-methods": "GET, POST, PUT, DELETE, OPTIONS",
                    "access-control-allow-headers": "*",
                    "access-control-max-age": "600",
                },
            )
        response = await call_next(request)
        if origin:
            response.headers["access-control-allow-origin"] = origin
            response.headers["access-control-allow-credentials"] = "true"
            response.headers["vary"] = "origin"
        return response


app.add_middleware(AllowOriginMiddleware)

# 注册路由
app.include_router(auth.router, prefix="/api/v1")
app.include_router(chat.router, prefix="/api/v1")
app.include_router(memories.router, prefix="/api/v1")
app.include_router(push.router, prefix="/api/v1")

# 根路径健康检查
@app.get("/health")
async def health_check():
    from .memory import store as memory_store

    return {
        "status": "ok",
        "message": "Assistant backend is running",
        "database": "ready" if database.DB_READY else "unavailable",
        # vector = 语义检索可用；keyword = 未配置 embedding，走关键词降级
        "memory": memory_store.mode() if database.DB_READY else "unavailable",
    }
