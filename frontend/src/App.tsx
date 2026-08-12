import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  streamChat,
  connectPush,
  fetchHistory,
  clearHistory,
  ackReminder,
  type ChatMessage,
  type PushPayload,
} from './api'
import {
  fetchMe,
  getToken,
  getUser,
  logout,
  setUnauthorizedHandler,
  type AuthUser,
} from './auth'
import { getClientId } from './config'
import LoginPage from './LoginPage'
import MemoryPanel from './MemoryPanel'
import RemindersPanel from './RemindersPanel'
import './styles.css'

// 当前会话标识：同一 thread_id 共享短期记忆（PostgreSQL checkpointer）。
// 后端会自动加上 user_id 命名空间（{user_id}::{thread_id}），
// 所以这里用固定值也不会串到别的账号。
const THREAD_ID = 'default'

export default function App() {
  // 会话状态：undefined = 还在校验令牌，null = 未登录
  const [user, setUser] = useState<AuthUser | null | undefined>(undefined)

  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [input, setInput] = useState('')
  const [streaming, setStreaming] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [showMemory, setShowMemory] = useState(false)
  const [showReminders, setShowReminders] = useState(false)
  const [toast, setToast] = useState<PushPayload | null>(null)
  const [historyLoading, setHistoryLoading] = useState(false)
  // 阶段10：设备定位（"纬度,经度"），用于天气助手。null=未获取/被拒。
  const [geo, setGeo] = useState<string | null>(null)
  const endRef = useRef<HTMLDivElement>(null)
  // 用 ref 做硬防重：React 18 StrictMode / 快速连点可能导致 send 被触发两次
  const streamingRef = useRef(false)
  // 设备级稳定标识：跨端同步时用来过滤自己的回声（见 WS 回调）
  const clientId = useMemo(() => getClientId(), [])

  // 启动时校验本地令牌是否还有效
  useEffect(() => {
    let alive = true
    if (!getToken()) {
      setUser(null)
      return
    }
    fetchMe()
      .then((u) => alive && setUser(u))
      .catch(() => {
        if (!alive) return
        // 令牌确实失效时，authFetch 已经清掉会话了（getToken 变 null）。
        // 若令牌还在，说明只是后端暂时连不上——这时不该把人踢去登录页，
        // 先用本地缓存的身份放行，等真正发请求时再暴露问题。
        setUser(getToken() ? getUser() : null)
      })
    return () => {
      alive = false
    }
  }, [])

  // 任何一处请求发现令牌失效，都会回到这里
  const onSessionExpired = useCallback(() => {
    setUser(null)
    setMessages([])
    setShowMemory(false)
    setShowReminders(false)
    setError('登录已过期，请重新登录')
  }, [])

  useEffect(() => {
    setUnauthorizedHandler(onSessionExpired)
    return () => setUnauthorizedHandler(null)
  }, [onSessionExpired])

  // 主动推送（阶段6）：登录后建立 WS 连接，收到提醒弹出 toast
  useEffect(() => {
    if (!user) return
    const disconnect = connectPush(user.user_id, (p: PushPayload) => {
      if (p.type === 'reminder' && p.content) {
        // 常驻提醒：不自动消失，等用户点「知道了」确认（见下方 toast 操作）。
        // 即便用户当时没看，提醒也不会被标记完成，下次打开 App 仍能在列表里看到。
        setToast(p)
      } else if (p.type === 'chat') {
        // 阶段9 · 跨端对话同步：其它端发来的消息追加进来
        // origin 等于自己的 client_id 说明是「自己这端」发出的回声，丢弃
        if (p.origin && p.origin === clientId) return
        const incoming = p.messages ?? []
        if (incoming.length === 0) return
        setMessages((prev) => {
          // 去重：若最后一条用户消息内容相同，说明已在本地渲染过，跳过
          const lastUser = [...prev].reverse().find((m) => m.role === 'user')
          if (lastUser && lastUser.content === incoming[0].content) return prev
          return [...prev, ...incoming]
        })
      }
    })
    return disconnect
  }, [user, clientId])

  // 阶段9 · 登录后拉取历史对话：重启应用 / 网页刷新后仍能看到过往记录
  useEffect(() => {
    if (!user) return
    let alive = true
    setHistoryLoading(true)
    fetchHistory(THREAD_ID)
      .then((data) => {
        if (!alive) return
        setMessages(
          data.items.map((it) => ({ role: it.role, content: it.content })),
        )
      })
      .catch((e) => {
        if (alive) setError(e instanceof Error ? e.message : String(e))
      })
      .finally(() => {
        if (alive) setHistoryLoading(false)
      })
    return () => {
      alive = false
    }
  }, [user])

  const scrollToBottom = () => {
    endRef.current?.scrollIntoView({ behavior: 'smooth' })
  }

  // 阶段10 · 设备定位：拿到后缓存为 "纬度,经度"，随消息发给天气助手。
  // 用户拒绝 / 不支持时 geo 保持 null，天气助手会改问城市或走默认位置。
  const acquireLocation = useCallback(() => {
    if (typeof navigator === 'undefined' || !navigator.geolocation) return
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        const { latitude, longitude } = pos.coords
        setGeo(`${latitude},${longitude}`)
      },
      () => {
        // 静默失败：定位被拒或不可用，不阻断聊天
        setGeo(null)
      },
      { enableHighAccuracy: false, timeout: 8000, maximumAge: 600000 },
    )
  }, [])

  // 登录后尝试获取一次定位（用户授权后后续消息都带位置）
  useEffect(() => {
    if (!user) return
    acquireLocation()
  }, [user, acquireLocation])

  const send = async () => {
    const text = input.trim()
    if (!text || streamingRef.current) return
    streamingRef.current = true

    setError(null)
    // 立刻把用户消息和一条空的助手消息加入列表
    const userMsg: ChatMessage = { role: 'user', content: text }
    const assistantMsg: ChatMessage = { role: 'assistant', content: '' }
    setMessages((prev) => [...prev, userMsg, assistantMsg])
    setInput('')
    setStreaming(true)

    try {
      await streamChat(
        text,
        THREAD_ID,
        (chunk: string) => {
          // 把增量 token 追加到最后一条（助手）消息（必须不可变更新）
          setMessages((prev) => {
            const last = prev[prev.length - 1]
            if (!last || last.role !== 'assistant') return prev
            const next = [...prev]
            next[next.length - 1] = { ...last, content: last.content + chunk }
            return next
          })
          scrollToBottom()
        },
        clientId,
        geo,
      )

      // 检查最终内容是否包含错误标记
      setMessages((prev) => {
        const last = prev[prev.length - 1]
        if (last && last.content.includes('[ERROR]')) {
          setError(last.content.replace('[ERROR]', '后端错误：').trim())
        }
        return prev
      })
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      streamingRef.current = false
      setStreaming(false)
      scrollToBottom()
    }
  }

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      send()
    }
  }

  const doLogout = () => {
    logout()
    setUser(null)
    setMessages([])
    setError(null)
  }

  // 阶段9 · 清空当前会话（只删对话记录，不影响长期记忆）
  const clearConversation = async () => {
    if (streamingRef.current) return
    try {
      await clearHistory(THREAD_ID)
      setMessages([])
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }

  // 校验令牌期间先留白，避免登录页一闪而过
  if (user === undefined) {
    return (
      <div className="auth-page">
        <div className="empty">正在恢复登录状态…</div>
      </div>
    )
  }

  if (user === null) {
    return (
      <LoginPage
        onSuccess={(u) => {
          setUser(u)
          setError(null)
        }}
      />
    )
  }

  return (
    <div className="app">
      <header className="header">
        <div>
          <h1>个人助手</h1>
          <span className="subtitle">多智能体 · 长期记忆 · 流式对话 · 主动推送</span>
        </div>
        <div className="header-actions">
          <button
            className="ghost-btn"
            onClick={clearConversation}
            disabled={streaming}
            title="清空当前会话（不影响长期记忆）"
          >
            清空
          </button>
          <button className="ghost-btn" onClick={() => setShowReminders(true)}>
            提醒
          </button>
          <button
            className="ghost-btn"
            onClick={acquireLocation}
            title={geo ? `已定位：${geo}` : '获取当前位置（用于天气助手）'}
          >
            📍 定位{geo ? '✓' : ''}
          </button>
          <button className="ghost-btn" onClick={() => setShowMemory(true)}>
            记忆
          </button>
          <button className="ghost-btn" onClick={doLogout} title={`已登录：${user.username}`}>
            退出
          </button>
        </div>
      </header>

      <div className="messages">
        {historyLoading && (
          <div className="empty">正在加载历史对话…</div>
        )}
        {!historyLoading && messages.length === 0 && (
          <div className="empty">发送一条消息开始对话吧</div>
        )}
        {messages.map((m, i) => (
          <div key={i} className={`row ${m.role}`}>
            <div className="bubble">
              {m.content || (streaming && i === messages.length - 1 ? '…' : '')}
            </div>
          </div>
        ))}
        <div ref={endRef} />
      </div>

      {error && <div className="error-bar">⚠️ {error}</div>}

      <div className="composer">
        <textarea
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={onKeyDown}
          placeholder="输入消息，Enter 发送 / Shift+Enter 换行"
          rows={2}
          disabled={streaming}
        />
        <button onClick={send} disabled={streaming || !input.trim()}>
          {streaming ? '生成中…' : '发送'}
        </button>
      </div>

      {toast && (
        <div className="toast">
          <div className="toast-title">🔔 提醒</div>
          <div className="toast-body">{toast.content}</div>
          <div className="toast-actions">
            <button
              className="toast-btn"
              onClick={() => {
                if (toast.id != null) ackReminder(toast.id).catch(() => {})
                setToast(null)
              }}
            >
              知道了
            </button>
            <button className="toast-btn ghost" onClick={() => setToast(null)}>
              稍后
            </button>
          </div>
        </div>
      )}

      {showMemory && <MemoryPanel onClose={() => setShowMemory(false)} />}
      {showReminders && <RemindersPanel onClose={() => setShowReminders(false)} />}
    </div>
  )
}
