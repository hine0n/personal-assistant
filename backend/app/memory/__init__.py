"""长期记忆模块（阶段2）。

- ``store``      —— PostgreSQL + pgvector 存储 / 检索（带关键词降级）
- ``embeddings`` —— 可插拔的 embedding 客户端
- ``extractor``  —— 用 LLM 从对话里抽取值得长期保存的事实
"""
