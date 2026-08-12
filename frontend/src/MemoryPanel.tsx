import { useEffect, useState } from 'react'
import { fetchMemories, deleteMemory, type MemoryItem } from './api'

/**
 * 长期记忆面板。
 *
 * 让用户能看见助手记住了什么、并随时删掉——不可见的记忆很快会变成困扰。
 */
export default function MemoryPanel({ onClose }: { onClose: () => void }) {
  const [items, setItems] = useState<MemoryItem[]>([])
  const [mode, setMode] = useState<string>('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const load = async () => {
    setLoading(true)
    setError(null)
    try {
      const data = await fetchMemories()
      setItems(data.items)
      setMode(data.mode)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    load()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const remove = async (id: number) => {
    try {
      await deleteMemory(id)
      setItems((prev) => prev.filter((m) => m.id !== id))
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }

  return (
    <div className="drawer-mask" onClick={onClose}>
      <aside className="drawer" onClick={(e) => e.stopPropagation()}>
        <div className="drawer-head">
          <div>
            <strong>长期记忆</strong>
            {mode && (
              <span className={`tag ${mode}`}>
                {mode === 'vector' ? '语义检索' : '关键词检索'}
              </span>
            )}
          </div>
          <button className="icon-btn" onClick={load} title="刷新">
            ↻
          </button>
          <button className="icon-btn" onClick={onClose} title="关闭">
            ✕
          </button>
        </div>

        {error && <div className="error-bar">⚠️ {error}</div>}

        <div className="drawer-body">
          {loading && <div className="empty">加载中…</div>}
          {!loading && items.length === 0 && (
            <div className="empty">
              还没有记住任何事。
              <br />
              聊聊你的偏好、职业、正在做的项目，助手会自动记下来。
            </div>
          )}
          {items.map((m) => (
            <div key={m.id} className="mem-item">
              <span className="mem-text">{m.content}</span>
              <button
                className="icon-btn danger"
                onClick={() => remove(m.id)}
                title="删除这条记忆"
              >
                ✕
              </button>
            </div>
          ))}
        </div>

        <div className="drawer-foot">
          记忆在每轮对话后由模型自动抽取，跨会话生效。
        </div>
      </aside>
    </div>
  )
}
