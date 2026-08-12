// 调用后端接口。
//
// 聊天：POST /api/v1/chat/stream，返回 text/plain 分块流（每个 chunk 是一个 token）。
// 若模型调用失败，流末尾会包含 "[ERROR] 类型: 信息"，由 onToken 的调用方处理。
//
// 阶段8 起所有业务接口都需要登录：
//   - 身份由 Authorization: Bearer <JWT> 携带，不再传 user_id（后端从令牌解析）。
//   - 令牌失效统一由 authFetch 处理（清会话 + 回登录页），这里不重复判断 401。

import { getToken, handleUnauthorized, authFetchOk } from './auth'
import { API_BASE, WS_BASE, getClientId } from './config'

export { API_BASE }

export interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
}

export async function streamChat(
  message: string,
  threadId: string,
  onToken: (chunk: string) => void,
  clientId: string = getClientId(),
  location?: string | null,
): Promise<void> {
  const body: Record<string, unknown> = {
    message,
    thread_id: threadId,
    client_id: clientId,
  }
  // 阶段10：天气助手用的设备定位（"纬度,经度"）；不给则后端走默认/问城市
  if (location) body.location = location

  const res = await authFetchOk('/api/v1/chat/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })

  if (!res.body) throw new Error('后端未返回流式响应')

  const reader = res.body.getReader()
  const decoder = new TextDecoder('utf-8')
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    const chunk = decoder.decode(value, { stream: true })
    if (chunk) onToken(chunk)
  }
}

// ---------------- 历史对话（阶段9） ----------------

export interface HistoryItem {
  id: string | null
  role: 'user' | 'assistant'
  content: string
}

export interface HistoryResult {
  thread_id: string
  total: number
  truncated: boolean
  items: HistoryItem[]
}

/** 读取某个会话的历史消息（登录后调用，实现重启后仍可见历史对话）。 */
export async function fetchHistory(
  threadId: string,
  limit = 200,
): Promise<HistoryResult> {
  const res = await authFetchOk(
    `/api/v1/chat/history?thread_id=${encodeURIComponent(threadId)}&limit=${limit}`,
  )
  return res.json()
}

/** 清空某个会话的对话记录（只删 checkpoint，不影响长期记忆）。 */
export async function clearHistory(threadId: string): Promise<void> {
  await authFetchOk(
    `/api/v1/chat/history?thread_id=${encodeURIComponent(threadId)}`,
    { method: 'DELETE' },
  )
}

// ---------------- 长期记忆 ----------------

export interface MemoryItem {
  id: number
  content: string
  category: string
  source_thread: string | null
  created_at: string | null
}

export interface MemoryList {
  mode: 'vector' | 'keyword'
  enabled: boolean
  total: number
  items: MemoryItem[]
}

export async function fetchMemories(): Promise<MemoryList> {
  const res = await authFetchOk('/api/v1/memories')
  return res.json()
}

export async function deleteMemory(id: number): Promise<void> {
  await authFetchOk(`/api/v1/memories/${id}`, { method: 'DELETE' })
}

// ---------------- 主动推送（阶段6） ----------------

export interface ChatBroadcastMessage {
  role: 'user' | 'assistant'
  content: string
}

export interface PushPayload {
  type: string
  id?: number
  content?: string
  fire_at?: string | null
  // 阶段9 · 跨端对话同步
  thread_id?: string
  origin?: string
  messages?: ChatBroadcastMessage[]
}

/** 后端在令牌无效时用这个码关闭 WebSocket（与 push.py 的 WS_UNAUTHORIZED 对齐）。 */
const WS_UNAUTHORIZED = 4401

/**
 * 建立推送 WebSocket 连接，收到推送时回调 onPush。
 * 返回一个取消函数用于组件卸载时关闭。
 *
 * 浏览器的 WebSocket API 不能自定义请求头，所以令牌走查询参数 ?token=
 * （后端 push.py 同样约定）。生产环境请用 wss://，避免令牌在链路上明文暴露。
 */
export function connectPush(
  userId: string,
  onPush: (p: PushPayload) => void,
): () => void {
  let ws: WebSocket | null = null
  let closedByUser = false
  let retryTimer: ReturnType<typeof setTimeout> | null = null

  const connect = () => {
    // 每次重连都重新取令牌：可能已经过期换新了
    const token = getToken()
    if (!token) return // 未登录就不建通道，等登录后由 App 重新挂载

    ws = new WebSocket(
      `${WS_BASE}/api/v1/ws/${encodeURIComponent(userId)}?token=${encodeURIComponent(token)}`,
    )
    ws.onmessage = (ev) => {
      try {
        const payload = JSON.parse(ev.data) as PushPayload
        // 忽略握手 ack，其余（如 type:"reminder"）交给调用方
        if (payload.type !== 'connected') onPush(payload)
      } catch {
        /* 非 JSON 忽略 */
      }
    }
    ws.onclose = (ev) => {
      if (closedByUser) return
      if (ev.code === WS_UNAUTHORIZED) {
        // 令牌失效：必须停止重连。否则会以 2 秒一次的频率
        // 无限敲打服务器，而且永远不可能成功。
        handleUnauthorized()
        return
      }
      retryTimer = setTimeout(connect, 2000)
    }
    ws.onerror = () => ws?.close()
  }

  connect()

  return () => {
    closedByUser = true
    if (retryTimer) clearTimeout(retryTimer)
    ws?.close()
  }
}

// ---------------- 提醒 ----------------

export interface ReminderItem {
  id: number
  content: string
  fire_at: string
  done: boolean
  fired_at: string | null
  created_at: string
}

export async function fetchReminders(): Promise<ReminderItem[]> {
  const res = await authFetchOk('/api/v1/reminders')
  const data = await res.json()
  return data.items as ReminderItem[]
}

export async function createReminder(
  content: string,
  fireAtISO: string,
): Promise<void> {
  await authFetchOk('/api/v1/reminders', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ content, fire_at: fireAtISO }),
  })
}

export async function deleteReminder(id: number): Promise<void> {
  await authFetchOk(`/api/v1/reminders/${id}`, { method: 'DELETE' })
}

/** 确认一条提醒（点「知道了」时调用）。后端把它标记为已处理。 */
export async function ackReminder(id: number): Promise<void> {
  await authFetchOk(`/api/v1/reminders/${id}/ack`, { method: 'POST' })
}
