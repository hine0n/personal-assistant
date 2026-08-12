"""长期记忆存储与检索（PostgreSQL + pgvector，带关键词降级）。

两种检索模式，运行时自动选择：

* **向量模式** —— 配置了 embedding 端点时启用。用 pgvector 的余弦距离做语义
  检索，能召回「意思相近但用词完全不同」的记忆。
* **关键词模式** —— 没有 embedding 时的降级方案（例如只配了 DeepSeek）。
  用中文二元组 + ASCII 词做 ILIKE 匹配打分，再用「最近更新」补足名额。
  精度不如向量，但个人助手的长期事实通常只有几十条，全量兜底完全够用。

无论哪种模式，本模块的所有函数都**不向上抛异常**：记忆是增强功能，
任何故障都只应让助手「忘事」，不该让对话挂掉。
"""

import re
from typing import Any, Dict, List, Optional

from ..core.config import settings
from ..core.database import get_pool
from . import embeddings

TABLE = "long_term_memories"

# setup() 探测结果：是否真的可以用向量列
_vector_ready = False
_setup_done = False


def vector_ready() -> bool:
    """当前是否具备向量检索能力（扩展已装 + 列维度匹配 + embedding 可用）。"""
    return _vector_ready and embeddings.is_configured()


def mode() -> str:
    return "vector" if vector_ready() else "keyword"


# --------------------------------------------------------------------------
# 建表
# --------------------------------------------------------------------------

async def setup() -> None:
    """创建扩展 / 表 / 索引。已存在时幂等；失败则降级为关键词模式。"""
    global _vector_ready, _setup_done
    pool = await get_pool()
    dim = settings.EMBEDDING_DIM

    async with pool.connection() as conn:
        # 1) 尝试启用 pgvector。没有权限或镜像不带扩展时降级。
        vector_ok = True
        try:
            await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        except Exception as e:  # noqa: BLE001
            vector_ok = False
            print(f"⚠️  pgvector 扩展不可用，长期记忆将只用关键词检索：{e}")

        # 2) 建表。embedding 列可空 —— 关键词模式下写入的记忆没有向量，
        #    之后补配 embedding 端点时可以再回填。
        embed_col = f"embedding vector({dim})," if vector_ok else ""
        await conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE} (
                id            BIGSERIAL PRIMARY KEY,
                user_id       TEXT NOT NULL DEFAULT 'default',
                content       TEXT NOT NULL,
                category      TEXT NOT NULL DEFAULT 'fact',
                source_thread TEXT,
                {embed_col}
                keywords      text[],
                created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
                updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        # 3) 去重索引：同一用户下内容完全相同的事实只存一条
        await conn.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS ux_ltm_user_content "
            f"ON {TABLE} (user_id, md5(content))"
        )
        await conn.execute(
            f"CREATE INDEX IF NOT EXISTS ix_ltm_user_updated "
            f"ON {TABLE} (user_id, updated_at DESC)"
        )

        # 4) 校验已存在表的向量维度是否与当前配置一致。
        #    pg_attribute.atttypmod 对 vector 类型就是维度值。
        if vector_ok:
            cur = await conn.execute(
                """
                SELECT a.atttypmod
                FROM pg_attribute a
                WHERE a.attrelid = %s::regclass AND a.attname = 'embedding'
                """,
                (TABLE,),
            )
            row = await cur.fetchone()
            if row is None:
                # 老表建于无扩展时期，缺列 —— 补一列
                try:
                    await conn.execute(
                        f"ALTER TABLE {TABLE} ADD COLUMN embedding vector({dim})"
                    )
                    actual = dim
                except Exception as e:  # noqa: BLE001
                    print(f"⚠️  无法补建 embedding 列：{e}")
                    actual = -1
            else:
                actual = row[0]

            if actual != dim:
                vector_ok = False
                print(
                    f"⚠️  {TABLE}.embedding 现有维度 {actual} 与 EMBEDDING_DIM={dim} "
                    f"不一致，已降级为关键词检索。如需切换模型，请先删表："
                    f'DROP TABLE {TABLE};'
                )
            else:
                # HNSW 索引：无需预训练数据，小数据量也能建
                try:
                    await conn.execute(
                        f"CREATE INDEX IF NOT EXISTS ix_ltm_embedding ON {TABLE} "
                        f"USING hnsw (embedding vector_cosine_ops)"
                    )
                except Exception as e:  # noqa: BLE001
                    # 索引建不出来不影响功能，只是全表扫描
                    print(f"ℹ️  HNSW 索引未创建（不影响功能）：{e}")

        # 5) 校验 keywords 列（老表建于加该列之前，可能没有）
        try:
            cur = await conn.execute(
                """
                SELECT 1 FROM pg_attribute a
                WHERE a.attrelid = %s::regclass AND a.attname = 'keywords'
                """,
                (TABLE,),
            )
            if not await cur.fetchone():
                await conn.execute(f"ALTER TABLE {TABLE} ADD COLUMN keywords text[]")
        except Exception as e:  # noqa: BLE001
            print(f"⚠️  无法补建 keywords 列：{e}")

    _vector_ready = vector_ok
    _setup_done = True
    print(f"✅ 长期记忆就绪（检索模式：{mode()}，维度 {dim}）")


# --------------------------------------------------------------------------
# 写入
# --------------------------------------------------------------------------

async def add_memories(
    contents: List[str],
    user_id: str = "default",
    category: str = "fact",
    source_thread: Optional[str] = None,
    keywords: Optional[List[List[str]]] = None,
) -> int:
    """批量写入长期记忆，返回实际新增条数。完全相同的内容会被去重跳过。

    ``keywords`` 与 ``contents`` 对齐，每条记忆一组检索标签（text[]）。
    未提供则为 NULL（检索时只靠 content 命中）。
    """
    items = [c.strip() for c in contents if c and c.strip()]
    if not items or not _setup_done:
        return 0

    vecs: Optional[List[List[float]]] = None
    if vector_ready():
        vecs = await embeddings.embed_many(items)

    inserted = 0
    try:
        pool = await get_pool()
        async with pool.connection() as conn:
            for i, content in enumerate(items):
                # 该条对应的关键词（最多 8 个），None 表示未提供
                kws = None
                if keywords and i < len(keywords) and keywords[i]:
                    kws = keywords[i][:8]

                vec_literal = (
                    embeddings.to_pgvector(vecs[i]) if vecs and i < len(vecs) else None
                )
                # 语义近重复检查：内容不同但意思几乎一样时不重复入库
                if vec_literal is not None:
                    cur = await conn.execute(
                        f"SELECT 1 FROM {TABLE} WHERE user_id = %s AND embedding IS NOT NULL "
                        f"AND 1 - (embedding <=> %s::vector) > 0.95 LIMIT 1",
                        (user_id, vec_literal),
                    )
                    if await cur.fetchone():
                        continue

                if _vector_ready:
                    sql = (
                        f"INSERT INTO {TABLE} (user_id, content, category, source_thread, embedding, keywords) "
                        f"VALUES (%s, %s, %s, %s, %s::vector, %s) "
                        f"ON CONFLICT (user_id, md5(content)) DO NOTHING"
                    )
                    params: tuple = (
                        user_id, content, category, source_thread, vec_literal, kws,
                    )
                else:
                    sql = (
                        f"INSERT INTO {TABLE} (user_id, content, category, source_thread, keywords) "
                        f"VALUES (%s, %s, %s, %s, %s) "
                        f"ON CONFLICT (user_id, md5(content)) DO NOTHING"
                    )
                    params = (user_id, content, category, source_thread, kws)

                cur = await conn.execute(sql, params)
                inserted += cur.rowcount or 0
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  写入长期记忆失败：{type(e).__name__}: {e}")
    return inserted


# --------------------------------------------------------------------------
# 检索
# --------------------------------------------------------------------------

_CJK = r"\u4e00-\u9fff"


def _terms(query: str, limit: int = 12) -> List[str]:
    """把查询拆成检索词：ASCII 单词 + 中文二元组。

    中文不做分词（不引入 jieba 这类额外依赖），二元组已能覆盖大部分
    「代号」「生日」「喜欢」等关键概念的字面匹配。
    """
    out: List[str] = []
    for w in re.findall(r"[A-Za-z0-9_]{2,}", query):
        out.append(w.lower())
    for run in re.findall(f"[{_CJK}]{{2,}}", query):
        for i in range(len(run) - 1):
            out.append(run[i : i + 2])
    # 去重保序
    seen = set()
    uniq = []
    for t in out:
        if t not in seen:
            seen.add(t)
            uniq.append(t)
    return uniq[:limit]


async def search(
    query: str,
    user_id: str = "default",
    top_k: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """检索与 query 相关的长期记忆，返回 [{content, category, score}, ...]。"""
    if not _setup_done:
        return []
    k = top_k or settings.MEMORY_TOP_K

    try:
        pool = await get_pool()
    except Exception:  # noqa: BLE001
        return []

    # ---- 向量模式 ----
    if vector_ready():
        vec = await embeddings.embed_one(query)
        if vec is not None:
            try:
                async with pool.connection() as conn:
                    cur = await conn.execute(
                        f"SELECT content, category, 1 - (embedding <=> %s::vector) AS score "
                        f"FROM {TABLE} "
                        f"WHERE user_id = %s AND embedding IS NOT NULL "
                        f"ORDER BY embedding <=> %s::vector LIMIT %s",
                        (embeddings.to_pgvector(vec), user_id, embeddings.to_pgvector(vec), k),
                    )
                    rows = await cur.fetchall()
                return [
                    {"content": r[0], "category": r[1], "score": float(r[2])}
                    for r in rows
                    if float(r[2]) >= settings.MEMORY_MIN_SCORE
                ]
            except Exception as e:  # noqa: BLE001
                print(f"⚠️  向量检索失败，回退关键词：{type(e).__name__}: {e}")

    # ---- 关键词降级模式 ----
    # 精度低，所以放宽名额（top_k*3，上限 20），靠 LLM 自行取舍。
    # 命中范围：content 正文 或 keywords 标签数组（keywords::text 把数组拍平成字符串）。
    limit = min(max(k * 3, 10), 20)
    terms = _terms(query)
    try:
        async with pool.connection() as conn:
            if terms:
                # 命中的检索词越多分越高；再按更新时间兜底排序
                conds = []
                params: List[Any] = []
                for t in terms:
                    like = f"%{t}%"
                    conds.append(
                        "(CASE WHEN content ILIKE %s OR keywords::text ILIKE %s THEN 1 ELSE 0 END)"
                    )
                    params.extend([like, like])
                score_expr = " + ".join(conds)
                params.append(user_id)
                params.append(limit)
                cur = await conn.execute(
                    f"SELECT content, category, ({score_expr}) AS hits "
                    f"FROM {TABLE} WHERE user_id = %s "
                    f"ORDER BY hits DESC, updated_at DESC LIMIT %s",
                    tuple(params),
                )
            else:
                cur = await conn.execute(
                    f"SELECT content, category, 0 FROM {TABLE} WHERE user_id = %s "
                    f"ORDER BY updated_at DESC LIMIT %s",
                    (user_id, limit),
                )
            rows = await cur.fetchall()
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  关键词检索失败：{type(e).__name__}: {e}")
        return []

    return [{"content": r[0], "category": r[1], "score": float(r[2])} for r in rows]


# --------------------------------------------------------------------------
# 管理（供 /memories 接口使用）
# --------------------------------------------------------------------------

async def list_memories(user_id: str = "default", limit: int = 100) -> List[Dict[str, Any]]:
    if not _setup_done:
        return []
    try:
        pool = await get_pool()
        async with pool.connection() as conn:
            cur = await conn.execute(
                f"SELECT id, content, category, source_thread, created_at "
                f"FROM {TABLE} WHERE user_id = %s ORDER BY updated_at DESC LIMIT %s",
                (user_id, limit),
            )
            rows = await cur.fetchall()
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  读取记忆失败：{type(e).__name__}: {e}")
        return []
    return [
        {
            "id": r[0],
            "content": r[1],
            "category": r[2],
            "source_thread": r[3],
            "created_at": r[4].isoformat() if r[4] else None,
        }
        for r in rows
    ]


async def delete_memory(memory_id: int, user_id: str = "default") -> bool:
    if not _setup_done:
        return False
    try:
        pool = await get_pool()
        async with pool.connection() as conn:
            cur = await conn.execute(
                f"DELETE FROM {TABLE} WHERE id = %s AND user_id = %s", (memory_id, user_id)
            )
            return (cur.rowcount or 0) > 0
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  删除记忆失败：{type(e).__name__}: {e}")
        return False


async def clear_memories(user_id: str = "default") -> int:
    if not _setup_done:
        return 0
    try:
        pool = await get_pool()
        async with pool.connection() as conn:
            cur = await conn.execute(f"DELETE FROM {TABLE} WHERE user_id = %s", (user_id,))
            return cur.rowcount or 0
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  清空记忆失败：{type(e).__name__}: {e}")
        return 0
