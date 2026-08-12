import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 开发服务器将 /api 代理到后端（默认 http://localhost:8000），
// 避免浏览器跨域，也无需在前端硬编码后端地址。
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      // /api 同时承载 REST 与 WebSocket（推送通道 /api/v1/ws/...）。
      // ws:true 让 Vite 把 WebSocket 升级请求也代理到后端。
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
        ws: true,
      },
    },
  },
})
