"""长期记忆管理接口。

用途：让用户能看见、能删除助手记住的东西。
「记忆能被查看和删除」是这类产品的底线——不透明的记忆很快会变成困扰。

阶段7 起全部接口需要登录：user_id 由 JWT 解析得到（Depends(get_current_user)），
不再接受客户端自报。数据层原有的 WHERE user_id = %s 因此成为真正的越权防线。
"""

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ...core.config import settings
from ...core.security import get_current_user
from ...memory import store as memory_store

router = APIRouter()


class MemoryItem(BaseModel):
    id: int
    content: str
    category: str
    source_thread: Optional[str] = None
    created_at: Optional[str] = None


class MemoryListResponse(BaseModel):
    # vector（语义检索）或 keyword（关键词降级）
    mode: str
    enabled: bool
    total: int
    items: List[MemoryItem]


class AddMemoryRequest(BaseModel):
    contents: List[str]
    category: str = "fact"


class SearchRequest(BaseModel):
    query: str
    top_k: Optional[int] = None


@router.get("/memories", response_model=MemoryListResponse)
async def list_memories(limit: int = 100, user_id: str = Depends(get_current_user)):
    items = await memory_store.list_memories(user_id=user_id, limit=limit)
    return MemoryListResponse(
        mode=memory_store.mode(),
        enabled=settings.MEMORY_ENABLED,
        total=len(items),
        items=[MemoryItem(**i) for i in items],
    )


@router.post("/memories")
async def add_memories(req: AddMemoryRequest, user_id: str = Depends(get_current_user)):
    """手动写入记忆（也可用于导入历史资料）。"""
    n = await memory_store.add_memories(
        req.contents, user_id=user_id, category=req.category
    )
    return {"inserted": n, "mode": memory_store.mode()}


@router.post("/memories/search")
async def search_memories(req: SearchRequest, user_id: str = Depends(get_current_user)):
    """按语义（或关键词）检索记忆，主要用于调试召回效果。"""
    hits = await memory_store.search(req.query, user_id=user_id, top_k=req.top_k)
    return {"mode": memory_store.mode(), "hits": hits}


@router.delete("/memories/{memory_id}")
async def delete_memory(memory_id: int, user_id: str = Depends(get_current_user)):
    ok = await memory_store.delete_memory(memory_id, user_id=user_id)
    if not ok:
        # 别人的记忆也走这个分支：不区分「不存在」与「不属于你」，避免探测他人数据
        raise HTTPException(status_code=404, detail="记忆不存在或已删除")
    return {"deleted": memory_id}


@router.delete("/memories")
async def clear_memories(user_id: str = Depends(get_current_user)):
    n = await memory_store.clear_memories(user_id=user_id)
    return {"deleted": n}
