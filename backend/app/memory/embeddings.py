"""Embedding 客户端（可插拔，失败自动降级）。

设计要点
--------
1. **可选依赖**：未配置 ``EMBEDDING_BASE_URL`` / ``EMBEDDING_API_KEY`` 时，
   ``is_configured()`` 返回 False，上层记忆模块自动改用关键词检索。
   这样即便只有 DeepSeek（无 embeddings 接口）也能正常跑长期记忆。
2. **兼容非 OpenAI 端点**：``check_embedding_ctx_length=False`` 必须显式关闭，
   否则 LangChain 会先用 tiktoken 把文本切成 token id 数组再发送，
   硅基流动 / Ollama / vLLM 等端点只接受字符串，会直接报错。
3. **永不抛异常**：任何失败都返回 None 并打印一次告警，
   记忆功能降级但主对话链路不受影响。
"""

from typing import List, Optional

from ..core.config import settings

_embedder = None
# 连续失败达到阈值后彻底关闭，避免每轮对话都白白等待一次网络超时
_fail_count = 0
_MAX_FAILS = 3
_disabled = False
_dim_warned = False


def is_configured() -> bool:
    """是否配置了可用的 embedding 端点。"""
    if _disabled:
        return False
    return bool(settings.EMBEDDING_BASE_URL and settings.EMBEDDING_API_KEY)


def _get_embedder():
    global _embedder
    if _embedder is None:
        # 延迟导入：未启用 embedding 时不必付出导入成本
        from langchain_openai import OpenAIEmbeddings

        _embedder = OpenAIEmbeddings(
            model=settings.EMBEDDING_MODEL,
            api_key=settings.EMBEDDING_API_KEY,
            base_url=settings.EMBEDDING_BASE_URL,
            # 关键：见模块 docstring 第 2 点
            check_embedding_ctx_length=False,
        )
    return _embedder


def _check_dim(vec: List[float]) -> bool:
    """校验实际维度与配置是否一致，不一致则告警并禁用（否则入库会报错）。"""
    global _dim_warned, _disabled
    if len(vec) == settings.EMBEDDING_DIM:
        return True
    if not _dim_warned:
        _dim_warned = True
        print(
            f"⚠️  Embedding 维度不匹配：模型 {settings.EMBEDDING_MODEL} 实际输出 "
            f"{len(vec)} 维，但 EMBEDDING_DIM={settings.EMBEDDING_DIM}。"
            f"已关闭向量检索，改用关键词检索。请把 EMBEDDING_DIM 改为 {len(vec)} "
            f"并删除 long_term_memories 表后重启。"
        )
    _disabled = True
    return False


def _note_failure(e: Exception) -> None:
    global _fail_count, _disabled
    _fail_count += 1
    print(f"⚠️  Embedding 调用失败（{_fail_count}/{_MAX_FAILS}）：{type(e).__name__}: {e}")
    if _fail_count >= _MAX_FAILS:
        _disabled = True
        print("⚠️  Embedding 连续失败，已禁用向量检索，长期记忆改用关键词检索。")


async def embed_one(text: str) -> Optional[List[float]]:
    """把单条文本转成向量；不可用时返回 None。"""
    if not is_configured() or not text.strip():
        return None
    try:
        vec = await _get_embedder().aembed_query(text)
    except Exception as e:  # noqa: BLE001
        _note_failure(e)
        return None
    return vec if _check_dim(vec) else None


async def embed_many(texts: List[str]) -> Optional[List[List[float]]]:
    """批量转向量；不可用时返回 None（调用方据此降级）。"""
    if not is_configured() or not texts:
        return None
    try:
        vecs = await _get_embedder().aembed_documents(texts)
    except Exception as e:  # noqa: BLE001
        _note_failure(e)
        return None
    if not vecs or not _check_dim(vecs[0]):
        return None
    return vecs


def to_pgvector(vec: List[float]) -> str:
    """转成 pgvector 字面量 '[0.1,0.2,...]'，配合 ::vector 强转使用。"""
    return "[" + ",".join(f"{x:.7g}" for x in vec) + "]"
