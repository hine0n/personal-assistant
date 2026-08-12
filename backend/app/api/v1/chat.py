import asyncio
import re
from typing import Optional, Set

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessage
from pydantic import BaseModel

from ...agents.graph import get_graph
from ...core.config import settings
from ...core.auth_store import LEGACY_USER_ID
from ...core.ratelimit import limit_chat
from ...core.llm import LLMUnavailableError
from ...core.security import get_current_user
from ...memory import store as memory_store
from ...memory.extractor import extract_facts
from ...push import store as push_store
from ...push.extractor import extract_reminder
from ...push.notifier import hub

router = APIRouter()


class ChatRequest(BaseModel):
    message: str
    thread_id: str = "default"
    # 阶段7 起 user_id 不再由客户端提供，改为从 JWT 解析（见 Depends(get_current_user)）
    #
    # 阶段9：发起端标识。同一账号可能同时开着手机和网页，回复落库后会广播给
    # 该用户的所有在线端；发起端自己已经渲染过了，靠这个 id 把自己的回声过滤掉。
    client_id: str = ""
    # 阶段10：天气助手用的位置，格式 "纬度,经度"（来自前端设备定位），或城市名。
    # 不传则天气工具走默认城市 / 提示用户。
    location: Optional[str] = None


class ChatResponse(BaseModel):
    reply: str


# 会话 id 白名单。必须排除 "::"，否则 LEGACY 用户（其 thread 不加前缀）
# 只要传 "别人的uid::default" 就能读写他人会话 —— 见 _scoped_thread。
_THREAD_ID_RE = re.compile(r"^[A-Za-z0-9_\-.]{1,64}$")


def _scoped_thread(user_id: str, thread_id: str) -> str:
    """把会话 id 限定在用户命名空间内。

    LangGraph 的 checkpoint 只按 thread_id 存取。若不加前缀，两个用户
    都用默认的 thread_id="default" 时会读到同一份对话历史 —— 等于串聊天记录。

    首个账号（继承历史数据的 LEGACY_USER_ID）保持原样，
    这样加鉴权之前的旧会话记录不会凭空消失。
    """
    if not _THREAD_ID_RE.match(thread_id or ""):
        raise HTTPException(
            status_code=400,
            detail="thread_id 只能包含字母、数字、下划线、连字符和点，长度 1-64",
        )
    if user_id == LEGACY_USER_ID:
        return thread_id
    return f"{user_id}::{thread_id}"


# --------------------------------------------------------------------------
# 后台记忆抽取
#
# 放在响应之后异步执行，而不是做成图里的节点 —— 抽取要多花一次 LLM 调用，
# 塞进图里会让用户在回答说完后还要多等 1~2 秒才结束。业界（mem0/Zep）
# 也都是把写记忆放在主链路之外。
# --------------------------------------------------------------------------

# 持有强引用，否则 asyncio 可能在任务跑完前把它回收掉
_bg_tasks: Set[asyncio.Task] = set()


def _spawn(coro) -> None:
    """把协程挂到后台执行并持有强引用。

    流式响应被客户端中断时，生成器所在任务会被取消；此时在 finally 里直接
    await 会立刻再次抛 CancelledError，收尾逻辑（落库/抽取）就全丢了。
    改为另起任务，收尾就不受那次取消影响。
    """
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)


async def _extract_and_store(user_message: str, reply: str, user_id: str, thread_id: str) -> None:
    try:
        known = [m["content"] for m in await memory_store.list_memories(user_id, limit=30)]
        facts, keywords = await extract_facts(user_message, reply, known=known)
        if not facts:
            return
        n = await memory_store.add_memories(
            facts, user_id=user_id, source_thread=thread_id, keywords=keywords
        )
        if n:
            print(f"🧠 新增 {n} 条长期记忆（user={user_id}）：{facts}")
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  后台记忆抽取异常（已忽略）：{type(e).__name__}: {e}")


def _schedule_extraction(user_message: str, reply: str, user_id: str, thread_id: str) -> None:
    if not (settings.MEMORY_ENABLED and settings.MEMORY_EXTRACT_ENABLED):
        return
    if not reply.strip():
        return
    _spawn(_extract_and_store(user_message, reply, user_id, thread_id))


# --------------------------------------------------------------------------
# 后台提醒抽取（阶段6 · 主动推送）
#
# 与记忆抽取同一思路：用户说「10分钟后提醒我喝水」这类话时，不阻塞回复，
# 后台用 LLM 把时间换算成绝对时刻写入 reminders 表；到点后由调度器主动推送。
# 关键词预筛在 extractor 内完成，绝大多数普通消息不会触发 LLM 调用。
# --------------------------------------------------------------------------

async def _extract_and_store_reminder(user_message: str, user_id: str) -> None:
    try:
        parsed = await extract_reminder(user_message)
        if not parsed:
            return
        rid = await push_store.add_reminder(
            user_id=user_id, content=parsed["content"], fire_at=parsed["fire_at"]
        )
        print(f"⏰ 新增提醒（user={user_id}, id={rid}）：{parsed['content']} @ {parsed['fire_at']}")
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  后台提醒抽取异常（已忽略）：{type(e).__name__}: {e}")


def _schedule_reminder_extraction(user_message: str, user_id: str) -> None:
    if not settings.PUSH_ENABLED:
        return
    _spawn(_extract_and_store_reminder(user_message, user_id))


# --------------------------------------------------------------------------
# 阶段9 · 历史落库兜底 + 跨端广播
#
# LangGraph 只在节点**执行完成**后才写 checkpoint。流式回答途中用户切后台、
# 息屏或网络抖动导致连接断开时，专家节点会被取消，那一轮的 AI 回复根本不入库：
# 用户明明看到了回答，重开应用却只剩自己发的那句话。
#
# 实测（backend 探查）：
#   正常读完 → 2 条消息（human+ai），state.next = ()
#   读 3 个 chunk 就断开 → 只剩 1 条 human，state.next = ('general',)
#
# state.next 非空正说明「有节点没跑完」，据此判断是否需要补写，
# 并用 as_node 指定成那个未完成的节点，让图的状态重新变干净 ——
# 否则下次对话时 LangGraph 会先去恢复执行这个悬挂节点，导致重复生成。
# --------------------------------------------------------------------------

async def _persist_if_interrupted(config: dict, reply: str) -> bool:
    """流被中断时把已生成的回复补写进 checkpoint。返回是否真的补写了。"""
    if not reply.strip():
        # 一个 token 都没拿到（比如在 recall/supervisor 阶段就断了），
        # 补写反而会造出一条空回复，不如让这轮彻底作废。
        return False
    try:
        graph = await get_graph()
        state = await graph.aget_state(config)
        if not state.next:
            return False  # 图正常跑完，checkpoint 已经是完整的
        await graph.aupdate_state(
            config, {"messages": [AIMessage(content=reply)]}, as_node=state.next[0]
        )
        print(f"💾 流式中断，已补写回复到 checkpoint（thread={config['configurable']['thread_id']}）")
        return True
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  中断补写失败（已忽略）：{type(e).__name__}: {e}")
        return False


async def _broadcast_chat(
    user_id: str, thread_id: str, origin: str, user_text: str, reply: str
) -> None:
    """把这一轮对话推给该用户的其它在线端，实现跨端实时同步。

    复用阶段6 的 WebSocket 通道（本来就是按 user_id 分发的）。发起端凭
    origin 认出这是自己的回声并丢弃，不然消息会重复显示一遍。
    """
    if not reply.strip():
        return
    try:
        await hub.send_to_user(
            user_id,
            {
                "type": "chat",
                "thread_id": thread_id,
                "origin": origin or "",
                "messages": [
                    {"role": "user", "content": user_text},
                    {"role": "assistant", "content": reply},
                ],
            },
        )
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  对话跨端广播失败（已忽略）：{type(e).__name__}: {e}")


def _schedule_after_turn(
    config: dict,
    user_id: str,
    thread_id: str,
    origin: str,
    user_text: str,
    reply: str,
    check_interrupt: bool,
) -> None:
    """一轮对话结束后的收尾：补写落库 → 跨端广播 → 记忆/提醒抽取。

    补写必须排在广播之前：先保证历史落库，其它端收到消息后即使立刻刷新，
    也一定能从 /chat/history 读到同一份内容。
    """

    async def _run() -> None:
        if check_interrupt:
            await _persist_if_interrupted(config, reply)
        await _broadcast_chat(user_id, thread_id, origin, user_text, reply)

    _spawn(_run())
    _schedule_extraction(user_text, reply, user_id, thread_id)
    _schedule_reminder_extraction(user_text, user_id)


# --------------------------------------------------------------------------
# 接口
# --------------------------------------------------------------------------

@router.post("/chat", response_model=ChatResponse)
async def chat_endpoint(
    request: ChatRequest, user_id: str = Depends(get_current_user)
):
    limit_chat(user_id)
    try:
        config = {
            "configurable": {
                "thread_id": _scoped_thread(user_id, request.thread_id),
                "user_id": user_id,
            }
        }
        # 使用异步调用，避免阻塞事件循环（否则一个慢请求会卡住所有请求）
        graph = await get_graph()
        result = await graph.ainvoke(
            {"messages": [("user", request.message)], "location": request.location},
            config=config,
        )
        messages = result.get("messages") or []
        if not messages:
            raise HTTPException(status_code=500, detail="模型未返回任何消息")
        reply = messages[-1].content
        # 非流式是一次性执行完的，不存在「中断到一半」的状态，无需补写
        _schedule_after_turn(
            config,
            user_id,
            request.thread_id,
            request.client_id,
            request.message,
            reply,
            check_interrupt=False,
        )
        return ChatResponse(reply=reply)
    except LLMUnavailableError:
        # 主模型与备用模型都挂了（或熔断中且无备用）→ 友好 503，不暴露内部细节
        raise HTTPException(status_code=503, detail="模型服务暂时不可用，请稍后再试")
    except HTTPException:
        raise
    except Exception as e:
        # 暴露异常类型，便于前端/排查定位（如 AuthenticationError=缺/错 API key）
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")


@router.post("/chat/stream")
async def chat_stream_endpoint(
    request: ChatRequest, user_id: str = Depends(get_current_user)
):
    """流式聊天：逐 token 输出模型回复（text/plain 分块传输）。

    前端用 fetch + ReadableStream 读取，将每个 chunk 累加到消息气泡。
    若 LLM 调用失败（如鉴权/网络），会在流末尾输出一行错误标识，
    前端据此提示用户，而不会让整个连接异常断开。
    """
    limit_chat(user_id)
    config = {
        "configurable": {
            "thread_id": _scoped_thread(user_id, request.thread_id),
            "user_id": user_id,
        }
    }

    async def event_generator():
        # 累积完整回复，供流结束后的落库补写、跨端广播与记忆抽取使用
        collected: list[str] = []
        try:
            graph = await get_graph()
            # 注意：图内专家节点调用的是 llm.ainvoke()（完整生成），
            # 若用 graph.astream(stream_mode="messages") 拿到的是完整消息快照，
            # 前端每次追加会重复。改用 astream_events 捕获 LLM 内部真正的 token 流。
            async for event in graph.astream_events(
                {"messages": [("user", request.message)], "location": request.location},
                config=config,
                version="v2",
            ):
                if event.get("event") == "on_chat_model_stream":
                    # 过滤掉 supervisor 节点的 token（路由判断不应暴露给前端）
                    node = event.get("metadata", {}).get("langgraph_node")
                    if node == "supervisor":
                        continue
                    token_chunk = event.get("data", {}).get("chunk")
                    content = getattr(token_chunk, "content", None) if token_chunk else None
                    if content:
                        collected.append(content)
                        yield content
        except LLMUnavailableError:
            # 流中模型不可用：友好提示，避免连接异常中断
            yield "\n[ERROR] 模型服务暂时不可用，请稍后再试"
        except Exception as e:
            # 流中报错：以标记行告知前端，避免连接异常中断
            yield f"\n[ERROR] {type(e).__name__}: {e}"
        finally:
            # 客户端中途断开时这里同样会执行，但当前任务已被取消，
            # 不能在此 await —— 收尾一律交给独立的后台任务。
            _schedule_after_turn(
                config,
                user_id,
                request.thread_id,
                request.client_id,
                request.message,
                "".join(collected),
                check_interrupt=True,
            )

    return StreamingResponse(
        event_generator(),
        media_type="text/plain; charset=utf-8",
    )


# --------------------------------------------------------------------------
# 阶段9 · 历史对话
#
# 对话内容本来就存在 PostgreSQL 的 checkpoint 里（LangGraph 用它做短期记忆），
# 之前只是没有接口读出来。所以这里不另建消息表、不做双写 ——
# 少一份数据就少一处不一致，而且加鉴权之前的旧对话也能直接显示出来。
# --------------------------------------------------------------------------

# checkpoint 里除了对话消息还可能有工具调用等中间产物，只放行这两类
_ROLE_MAP = {"human": "user", "ai": "assistant"}


@router.get("/chat/history")
async def chat_history(
    thread_id: str = "default",
    limit: int = Query(200, ge=1, le=1000),
    user_id: str = Depends(get_current_user),
):
    """读取某个会话的历史消息（按时间正序，取最近 limit 条）。"""
    scoped = _scoped_thread(user_id, thread_id)
    try:
        graph = await get_graph()
        state = await graph.aget_state({"configurable": {"thread_id": scoped}})
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")

    items = []
    for m in (state.values or {}).get("messages") or []:
        role = _ROLE_MAP.get(getattr(m, "type", ""))
        if not role:
            continue
        content = getattr(m, "content", "")
        if not isinstance(content, str) or not content.strip():
            continue
        items.append({"id": getattr(m, "id", None), "role": role, "content": content})

    total = len(items)
    return {
        "thread_id": thread_id,
        "total": total,
        "truncated": total > limit,
        "items": items[-limit:],
    }


@router.delete("/chat/history")
async def clear_chat_history(
    thread_id: str = "default", user_id: str = Depends(get_current_user)
):
    """清空某个会话：连同 LangGraph 的短期记忆一起删。

    注意这里删的只是「对话记录」。长期记忆（memories 表）是另一套存储，
    不受影响 —— 用户清聊天记录通常不是想让助手忘掉自己是谁。
    """
    scoped = _scoped_thread(user_id, thread_id)
    try:
        graph = await get_graph()
        checkpointer = graph.checkpointer
        if checkpointer is None:
            raise HTTPException(status_code=503, detail="checkpointer 未就绪")
        await checkpointer.adelete_thread(scoped)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")
    return {"ok": True, "thread_id": thread_id}
