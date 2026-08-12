/// <reference types="@capacitor/cli" />
import type { CapacitorConfig } from '@capacitor/cli'

// Capacitor 配置：把前端（dist/）打包进 Android/iOS 原生壳。
// 说明：
// - webDir: 生产构建输出目录，npx cap sync 会把它复制到原生工程的 assets。
// - appId / appName: 安装到手机后的包名与应用名。
// - server.androidScheme: 用 https 加载本地 WebView。关键修复：Vite 产出的
//   `<script type="module" crossorigin>` 在默认 http://localhost 下会被 Android
//   WebView 的 CORS 拦截导致白屏；改用 https://localhost 后同源加载正常。
// - 后端地址不在这里配，由前端运行时按平台切换（见 src/api.ts）。
const config: CapacitorConfig = {
  appId: 'com.personalassistant.app',
  appName: 'Personal Assistant',
  webDir: 'dist',
  server: {
    androidScheme: 'https',
  },
}

export default config
