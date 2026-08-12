// 后端地址解析。
//
// 单独成文件是为了避免 auth.ts 与 api.ts 相互 import 成环
// （api 需要 auth 注入令牌，auth 需要基地址发登录请求）。
//
// - Web 端：用相对路径（空字符串），开发时由 Vite 代理（vite.config.ts）转发到后端，
//   生产部署时由托管前端同一域名的反向代理（如 nginx）转发。
// - Native（Android）端：手机上的 localhost 是手机自己，不是运行后端的电脑，
//   因此必须切换到真实后端地址。

import { Capacitor } from '@capacitor/core'

// Native 下的后端基地址：
//   默认 10.0.2.2 是 Android 模拟器访问宿主机（运行后端的电脑）的保留 IP。
//   真机调试 / 构建 APK 时，改为电脑的局域网 IP，例如：
//     VITE_API_URL=http://192.168.1.50:8000 npm run build
const NATIVE_API_BASE = import.meta.env.VITE_API_URL ?? 'http://10.0.2.2:8000'

/** REST 基地址。Web 为 ''（相对路径），Native 为绝对地址。 */
export const API_BASE = Capacitor.isNativePlatform() ? NATIVE_API_BASE : ''

/** WebSocket 基地址。Web 走同源（由 Vite 代理升级），Native 把 http 换成 ws。 */
export const WS_BASE = Capacitor.isNativePlatform()
  ? NATIVE_API_BASE.replace(/^http/, 'ws')
  : `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}`

// --------------------------------------------------------------------------
// 阶段9 · 设备级稳定标识
//
// 同一账号可能同时开着手机和网页。一轮对话落库后，后端会把这条消息通过
// WebSocket 广播给该用户的所有在线端（实现「跨端看到对话记录」）。发起的那一端
// 自己已经渲染过了，靠这个 client_id 认出这是自己的回声并丢弃，避免重复显示。
//
// 它只用于「回声抑制」，不参与鉴权；即便不同端恰好相同也无安全风险。
// 存进 localStorage：App / 网页重启后仍是同一身份，多开标签页也共享。
// --------------------------------------------------------------------------

const CLIENT_ID_KEY = 'pa.client_id'

function _genClientId(): string {
  try {
    if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
      return crypto.randomUUID()
    }
  } catch {
    /* 老浏览器兜底 */
  }
  return `c_${Date.now().toString(16)}_${Math.random().toString(16).slice(2)}`
}

/** 取设备级稳定 client_id（首次调用时生成并持久化）。 */
export function getClientId(): string {
  try {
    let id = localStorage.getItem(CLIENT_ID_KEY)
    if (!id) {
      id = _genClientId()
      localStorage.setItem(CLIENT_ID_KEY, id)
    }
    return id
  } catch {
    return 'unknown'
  }
}
