// 阶段8 · 前端会话管理。
//
// 后端（阶段7）起，user_id 不再由客户端自报，而是从 JWT 解析。
// 前端因此只需做三件事：拿到令牌、每次请求带上、令牌失效时回登录页。

import { API_BASE } from './config'

const TOKEN_KEY = 'pa.token'
const USER_KEY = 'pa.user'

export interface AuthUser {
  user_id: string
  username: string
}

interface TokenResponse {
  access_token: string
  token_type: string
  user_id: string
  username: string
}

// ---------------- 会话持久化 ----------------
//
// 用 localStorage：Capacitor 已配置 androidScheme:'https'，WebView 的 origin
// 固定为 https://localhost，因此 App 重启后令牌仍在，不用每次重新登录。

export function getToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY)
  } catch {
    return null // 隐私模式等禁用存储的场景
  }
}

export function getUser(): AuthUser | null {
  try {
    const raw = localStorage.getItem(USER_KEY)
    return raw ? (JSON.parse(raw) as AuthUser) : null
  } catch {
    return null
  }
}

function saveSession(res: TokenResponse): AuthUser {
  const user: AuthUser = { user_id: res.user_id, username: res.username }
  try {
    localStorage.setItem(TOKEN_KEY, res.access_token)
    localStorage.setItem(USER_KEY, JSON.stringify(user))
  } catch {
    /* 存不下也不阻断本次会话 */
  }
  return user
}

export function clearSession(): void {
  try {
    localStorage.removeItem(TOKEN_KEY)
    localStorage.removeItem(USER_KEY)
  } catch {
    /* ignore */
  }
}

// ---------------- 令牌失效的全局处理 ----------------
//
// 令牌过期可能在任意一次请求或 WebSocket 上暴露出来，让每个调用方各自处理
// 既啰嗦又容易漏。这里集中成一个事件：清会话 + 通知 App 切回登录页。

let unauthorizedHandler: (() => void) | null = null

/** 由 App 注册：令牌失效时被调用（用于切回登录页）。 */
export function setUnauthorizedHandler(fn: (() => void) | null): void {
  unauthorizedHandler = fn
}

/** 令牌已失效：清掉本地会话并通知 App。 */
export function handleUnauthorized(): void {
  clearSession()
  unauthorizedHandler?.()
}

// ---------------- 请求封装 ----------------

/** 从后端错误响应里取出 detail 文案；取不到就退回状态码。 */
async function explainError(res: Response): Promise<string> {
  const text = await res.text().catch(() => '')
  if (text) {
    try {
      const data = JSON.parse(text)
      if (typeof data?.detail === 'string') return data.detail
      if (Array.isArray(data?.detail) && data.detail[0]?.msg) {
        return String(data.detail[0].msg) // FastAPI 校验错误
      }
    } catch {
      /* 不是 JSON，原样用 */
    }
  }
  if (res.status === 429) return '操作过于频繁，请稍后再试'
  return text || `请求失败 (${res.status})`
}

/**
 * 带鉴权的 fetch：自动附加 Authorization，并在令牌失效时统一登出。
 *
 * 401 会触发全局登出后再抛错，调用方无需各自判断。
 */
export async function authFetch(
  path: string,
  init: RequestInit = {},
): Promise<Response> {
  const token = getToken()
  const headers = new Headers(init.headers)
  if (token) headers.set('Authorization', `Bearer ${token}`)

  const res = await fetch(`${API_BASE}${path}`, { ...init, headers })

  if (res.status === 401) {
    handleUnauthorized()
    throw new Error('登录已过期，请重新登录')
  }
  return res
}

/** authFetch + 非 2xx 直接抛出可读错误。 */
export async function authFetchOk(
  path: string,
  init: RequestInit = {},
): Promise<Response> {
  const res = await authFetch(path, init)
  if (!res.ok) throw new Error(await explainError(res))
  return res
}

// ---------------- 认证接口 ----------------
//
// 登录/注册不走 authFetch：这两个接口返回 401 表示「密码错」，
// 属于正常业务反馈，不该触发全局登出。

async function postCredentials(
  path: string,
  username: string,
  password: string,
): Promise<AuthUser> {
  let res: Response
  try {
    res = await fetch(`${API_BASE}${path}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password }),
    })
  } catch {
    // 网络层失败（连不上后端）。安卓端最常见原因：
    // ① 电脑 Windows 防火墙挡住了 8000 端口入站；
    // ② 手机与电脑不在同一 Wi-Fi / 用了数据流量；
    // ③ 后端没用 ./run.sh（绑定 0.0.0.0）启动。
    throw new Error(
      `无法连接后端（${API_BASE}）。请确认：① 后端已用 ./run.sh 启动；` +
        `② 手机与电脑连同一个 Wi-Fi；③ Windows 防火墙允许 8000 端口入站。` +
        `用数据流量/热点无法访问电脑局域网地址。`,
    )
  }
  if (!res.ok) throw new Error(await explainError(res))
  return saveSession((await res.json()) as TokenResponse)
}

export function login(username: string, password: string): Promise<AuthUser> {
  return postCredentials('/api/v1/auth/login', username, password)
}

export function register(username: string, password: string): Promise<AuthUser> {
  return postCredentials('/api/v1/auth/register', username, password)
}

/**
 * 校验本地令牌是否仍然有效（启动时调用）。
 *
 * 无效会经 authFetch 触发登出；网络不通则抛错，由调用方决定是否放行离线状态。
 */
export async function fetchMe(): Promise<AuthUser> {
  const res = await authFetchOk('/api/v1/auth/me')
  const data = await res.json()
  return { user_id: data.id ?? data.user_id, username: data.username }
}

export function logout(): void {
  clearSession()
}

// ---------------- 前端侧输入校验 ----------------
//
// 规则与后端 auth_store.validate_credentials 保持一致，
// 让用户在点提交之前就看到问题，少一次往返。

const USERNAME_RE = /^[A-Za-z0-9_.@-]{3,32}$/
export const MIN_PASSWORD_LEN = 6

export function validateCredentials(
  username: string,
  password: string,
): string | null {
  if (!USERNAME_RE.test(username)) {
    return '用户名需为 3-32 位的字母、数字或 _.@- 组合'
  }
  if (password.length < MIN_PASSWORD_LEN) {
    return `密码至少 ${MIN_PASSWORD_LEN} 位`
  }
  return null
}
