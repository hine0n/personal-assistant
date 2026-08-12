import time

import psycopg
from psycopg_pool import AsyncConnectionPool
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from .config import settings

# 标记数据库是否在启动时成功初始化（供运行时判断降级）
DB_READY = False

# 连接池与 checkpointer 必须在事件循环内创建（异步池构造即需要 running loop），
# 因此不能放在模块导入期，统一在首次使用时懒加载。
_pool = None
_checkpointer = None
_pool_opened = False


def _can_connect() -> tuple[bool, Exception | None]:
    """短超时连接探测，确认数据库可达。同步、快速，用于启动/请求前的快速判断。"""
    try:
        with psycopg.connect(settings.DATABASE_URL, connect_timeout=3) as c:
            c.execute("select 1")
        return True, None
    except Exception as e:  # noqa: BLE001
        return False, e


def _create_pool() -> None:
    """懒创建异步连接池 + 异步 checkpointer（仅创建，不打开）。"""
    global _pool, _checkpointer
    if _pool is None:
        # open=False：延迟打开，必须在事件循环内 await pool.open()
        # 注意：不要在此传 connect_timeout —— 异步池的 worker 线程里会因
        # 超时产生空消息的连接异常。快速失败由 _can_connect() 探测负责。
        _pool = AsyncConnectionPool(
            settings.DATABASE_URL,
            min_size=1,
            max_size=10,
            open=False,
            kwargs={"autocommit": True},
        )
        _checkpointer = AsyncPostgresSaver(_pool)


async def get_pool() -> AsyncConnectionPool:
    """获取已打开的异步连接池（懒加载单例）。数据库不可用时抛出明确异常。

    checkpointer 与长期记忆模块共用同一个池，避免开两份连接。
    """
    global _pool_opened
    if _pool is not None and _pool_opened:
        return _pool
    ok, err = _can_connect()
    if not ok:
        raise RuntimeError(f"数据库不可用：{err}")
    _create_pool()
    if not _pool_opened:
        await _pool.open()
        _pool_opened = True
    return _pool


async def get_checkpointer() -> AsyncPostgresSaver:
    """获取异步 checkpointer（懒加载单例）。数据库不可用时抛出明确异常。"""
    await get_pool()
    return _checkpointer


async def init_db(max_retries: int = 4, delay: float = 1.0) -> None:
    """创建必要的数据库表（如果不存在）。

    启动策略：先用一次**短超时连接探测**，确认数据库可达后再开连接池、
    执行迁移；若探测失败则直接降级，不调用会阻塞的 pool.open()/setup()，
    避免 uvicorn 卡在 "Waiting for application startup"。

    - 数据库服务根本没起（连接被拒绝/超时）：直接降级，不空等；
    - 容器刚启动尚未就绪：有限重试，给 docker-compose up 后留缓冲；
    - 任何情况下都不让整个后端进程崩溃（否则无数据库时 /health 都无响应）。
    """
    global DB_READY, _pool, _checkpointer, _pool_opened

    last_err: Exception | None = None
    for attempt in range(1, max_retries + 1):
        ok, err = _can_connect()
        if ok:
            break
        last_err = err
        msg = str(err).lower()
        # 服务根本没监听：没必要重试，直接降级
        if "refused" in msg or "ConnectionRefusedError" in type(err).__name__:
            break
        print(f"⏳ 数据库未就绪（{attempt}/{max_retries}），{delay}s 后重试…")
        time.sleep(delay)

    if not ok:
        print(
            f"⚠️  数据库暂不可用，后端已降级启动（聊天/记忆功能不可用）：{last_err}"
        )
        DB_READY = False
        return

    # 数据库可达，再开池并执行迁移（异步）
    try:
        _create_pool()
        if not _pool_opened:
            await _pool.open()
            _pool_opened = True
        await _checkpointer.setup()
        DB_READY = True
        # 长期记忆表（阶段2）。放在 DB_READY=True 之后：
        # 记忆是增强功能，建表失败只降级记忆，不影响主对话。
        try:
            from ..memory.store import setup as setup_memory

            await setup_memory()
        except Exception as e:  # noqa: BLE001
            print(f"⚠️  长期记忆表初始化失败，记忆功能不可用：{type(e).__name__}: {e}")
        # 阶段6：提醒 / 设备令牌表（推送增强功能，建表失败不影响主对话）
        try:
            from ..push.store import setup as setup_push

            await setup_push()
        except Exception as e:  # noqa: BLE001
            print(f"⚠️  推送表初始化失败，主动推送不可用：{type(e).__name__}: {e}")
        # 阶段7：用户表。与上面不同，这张表失败会导致**所有**业务接口 401，
        # 因此单独打一条醒目日志，便于第一时间定位。
        try:
            from .auth_store import setup as setup_users

            await setup_users()
        except Exception as e:  # noqa: BLE001
            print(f"❌ 用户表初始化失败，登录与全部受保护接口将不可用：{type(e).__name__}: {e}")
        print("✅ 数据库表初始化完成")
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  数据库已连通但初始化失败，后端降级启动：{e}")
        DB_READY = False
        try:
            if _pool is not None:
                await _pool.close()
        except Exception:  # noqa: BLE001
            pass
        # 重置，便于下次使用时重建一个干净的池
        _pool = None
        _checkpointer = None
        _pool_opened = False


async def close_db() -> None:
    """应用关闭时释放连接池，避免进程退出时的析构告警。"""
    global _pool, _checkpointer, _pool_opened
    if _pool is not None:
        try:
            await _pool.close()
        except Exception:  # noqa: BLE001
            pass
        _pool = None
        _checkpointer = None
        _pool_opened = False
