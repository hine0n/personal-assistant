"""外部工具：把真实世界的数据抓回来，交给专家节点注入 prompt。

这些工具不依赖 function calling（兼容任意 OpenAI 端点），而是：

1. 专家节点在调用 LLM 之前，先用 ``prepare(state)`` 抓数据；
2. 把结果拼进系统提示词，让 LLM 组织成自然语言回答。

任何失败都返回 ``None`` / 友好提示，绝不阻断对话。
"""

from . import weather, express

__all__ = ["weather", "express"]
