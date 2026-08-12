"""共享的 LLM 实例（带健壮性：超时 / 重试 / 备用模型 / 简单熔断）。

单独成模块的原因：``agents.graph`` 和 ``memory.extractor`` 都要用到模型，
如果放在 graph 里会形成 graph -> memory -> graph 的循环导入。

设计要点：
- ``get_llm()`` 返回 ``ResilientChatModel``，它**是** ``ChatOpenAI`` 的子类，
  因此 LangGraph 的流式（``astream_events`` 的 ``on_chat_model_stream``）行为完全不变。
- 主模型调用失败时（网络/鉴权瞬时错误、限流、超时）自动切换到备用模型；
  两个都失败则抛 ``LLMUnavailableError``，由 API 层转成友好的 503。
- 主模型连续失败达到阈值会触发**熔断**：在窗口期内直接快速失败（或转备用），
  避免对已经挂掉的模型反复打空请求。
"""

import threading
import time
from typing import Any, List, Optional, Sequence

from langchain_openai import ChatOpenAI

from .config import settings

# 惰性初始化：
# 1) 避免在模块导入期就构造 ChatOpenAI（缺 API key 时会直接抛 Missing credentials）；
# 2) 首次真正对话时才创建，并显式传入 settings 中的 key（支持通过 .env 配置）。
_llm = None


class LLMUnavailableError(RuntimeError):
    """主模型与备用模型都无法返回结果时抛出，供 API 层转成友好错误。"""


class CircuitBreaker:
    """进程内极简熔断：连续失败达阈值后，在窗口期内拒绝主模型调用。

    非分布式（与限流同理，自部署单进程足够）；多副本部署时每个进程各计各的。
    """

    def __init__(self, threshold: int = 5, open_seconds: int = 30):
        self.threshold = max(1, threshold)
        self.open_seconds = max(0, open_seconds)
        self._failures = 0
        self._open_until = 0.0  # 0 表示未熔断
        self._lock = threading.Lock()

    def allow(self) -> bool:
        """主模型当前是否允许调用。"""
        with self._lock:
            now = time.monotonic()
            if self._open_until and now < self._open_until:
                return False
            # 窗口已过，自动半开复位
            if self._open_until and now >= self._open_until:
                self._open_until = 0.0
                self._failures = 0
            return True

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._failures >= self.threshold:
                self._open_until = time.monotonic() + self.open_seconds

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._open_until = 0.0

    def __repr__(self) -> str:  # pragma: no cover - 仅便于调试
        return f"CircuitBreaker(failures={self._failures}, open_until={self._open_until})"


class ResilientChatModel(ChatOpenAI):
    """``ChatOpenAI`` 子类，叠加：熔断 + 备用模型 + 统一错误类型。

    对外仍是标准 chat model（``ainvoke`` / ``astream`` / ``with_structured_output``
    等全部继承），只是调用前后包了一层容错逻辑。
    """

    def __init__(self, *args: Any, fallback: Optional[ChatOpenAI] = None,
                 breaker: Optional[CircuitBreaker] = None, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._fallback = fallback
        self._breaker = breaker or CircuitBreaker()

    # ----- 内部：统一执行 + 容错 -----
    async def _call_primary_ainvoke(self, input: Any, *args: Any, **kwargs: Any):
        return await super().ainvoke(input, *args, **kwargs)

    def _call_primary_invoke(self, input: Any, *args: Any, **kwargs: Any):
        return super().invoke(input, *args, **kwargs)

    async def _call_fallback_ainvoke(self, input: Any, *args: Any, **kwargs: Any):
        if self._fallback is None:
            raise LLMUnavailableError("主模型失败，且未配置备用模型")
        return await self._fallback.ainvoke(input, *args, **kwargs)

    def _call_fallback_invoke(self, input: Any, *args: Any, **kwargs: Any):
        if self._fallback is None:
            raise LLMUnavailableError("主模型失败，且未配置备用模型")
        return self._fallback.invoke(input, *args, **kwargs)

    def _on_failure(self, exc: Exception) -> None:
        self._breaker.record_failure()
        # 让调用方能看到原始错误类型，便于排查（超时/鉴权/限流各自不同）
        if isinstance(exc, LLMUnavailableError):
            raise
        raise

    # ----- 公共接口 -----
    async def ainvoke(self, input: Any, *args: Any, **kwargs: Any):
        if not self._breaker.allow():
            # 已熔断：直接走备用（若有），否则快速失败
            return await self._call_fallback_ainvoke(input, *args, **kwargs)
        try:
            result = await self._call_primary_ainvoke(input, *args, **kwargs)
            self._breaker.record_success()
            return result
        except LLMUnavailableError:
            raise
        except Exception as e:  # noqa: BLE001
            self._breaker.record_failure()
            try:
                return await self._call_fallback_ainvoke(input, *args, **kwargs)
            except LLMUnavailableError:
                raise
            except Exception as fe:  # noqa: BLE001
                raise LLMUnavailableError(
                    f"主模型与备用模型均失败：{type(e).__name__}(主) / {type(fe).__name__}(备)"
                ) from fe

    def invoke(self, input: Any, *args: Any, **kwargs: Any):
        if not self._breaker.allow():
            return self._call_fallback_invoke(input, *args, **kwargs)
        try:
            result = self._call_primary_invoke(input, *args, **kwargs)
            self._breaker.record_success()
            return result
        except LLMUnavailableError:
            raise
        except Exception as e:  # noqa: BLE001
            self._breaker.record_failure()
            try:
                return self._call_fallback_invoke(input, *args, **kwargs)
            except LLMUnavailableError:
                raise
            except Exception as fe:  # noqa: BLE001
                raise LLMUnavailableError(
                    f"主模型与备用模型均失败：{type(e).__name__}(主) / {type(fe).__name__}(备)"
                ) from fe

    async def astream(self, input: Any, *args: Any, **kwargs: Any):
        if not self._breaker.allow() and self._fallback is None:
            raise LLMUnavailableError("主模型已熔断，且未配置备用模型")
        source = (
            self._fallback.astream(input, *args, **kwargs)
            if (not self._breaker.allow() and self._fallback is not None)
            else super().astream(input, *args, **kwargs)
        )
        try:
            async for chunk in source:
                yield chunk
            self._breaker.record_success()
        except LLMUnavailableError:
            raise
        except Exception as e:  # noqa: BLE001
            self._breaker.record_failure()
            if self._fallback is None:
                raise LLMUnavailableError(f"主模型失败：{type(e).__name__}: {e}") from e
            try:
                async for chunk in self._fallback.astream(input, *args, **kwargs):
                    yield chunk
            except Exception as fe:  # noqa: BLE001
                raise LLMUnavailableError(
                    f"主模型与备用模型均失败：{type(e).__name__}(主) / {type(fe).__name__}(备)"
                ) from fe

    def stream(self, input: Any, *args: Any, **kwargs: Any):
        if not self._breaker.allow() and self._fallback is None:
            raise LLMUnavailableError("主模型已熔断，且未配置备用模型")
        source = (
            self._fallback.stream(input, *args, **kwargs)
            if (not self._breaker.allow() and self._fallback is not None)
            else super().stream(input, *args, **kwargs)
        )
        try:
            for chunk in source:
                yield chunk
            self._breaker.record_success()
        except LLMUnavailableError:
            raise
        except Exception as e:  # noqa: BLE001
            self._breaker.record_failure()
            if self._fallback is None:
                raise LLMUnavailableError(f"主模型失败：{type(e).__name__}: {e}") from e
            try:
                for chunk in self._fallback.stream(input, *args, **kwargs):
                    yield chunk
            except Exception as fe:  # noqa: BLE001
                raise LLMUnavailableError(
                    f"主模型与备用模型均失败：{type(e).__name__}(主) / {type(fe).__name__}(备)"
                ) from fe


def _build_fallback() -> Optional[ChatOpenAI]:
    if not settings.LLM_FALLBACK_MODEL:
        return None
    return ChatOpenAI(
        model=settings.LLM_FALLBACK_MODEL,
        temperature=settings.TEMPERATURE,
        api_key=settings.LLM_FALLBACK_API_KEY or settings.OPENAI_API_KEY,
        base_url=settings.LLM_FALLBACK_BASE_URL or settings.OPENAI_BASE_URL,
        timeout=settings.LLM_TIMEOUT or None,
        max_retries=settings.LLM_MAX_RETRIES,
    )


def get_llm() -> ResilientChatModel:
    global _llm
    if _llm is None:
        breaker = CircuitBreaker(
            threshold=settings.LLM_CIRCUIT_FAILURE_THRESHOLD,
            open_seconds=settings.LLM_CIRCUIT_OPEN_SECONDS,
        )
        primary = ResilientChatModel(
            model=settings.MODEL_NAME,
            temperature=settings.TEMPERATURE,
            api_key=settings.OPENAI_API_KEY,
            base_url=settings.OPENAI_BASE_URL,
            timeout=settings.LLM_TIMEOUT or None,
            max_retries=settings.LLM_MAX_RETRIES,
            breaker=breaker,
        )
        primary._fallback = _build_fallback()
        _llm = primary
    return _llm
