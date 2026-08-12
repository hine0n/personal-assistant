# Android 端构建与运行指南（阶段 5 · 双端互通）

本文件说明如何把前端（React + Vite）打包成 Android App，并与 Web 端共享同一套后端与长期记忆。

## 一、前置环境（本机需自备）

| 依赖 | 版本要求 | 说明 |
|---|---|---|
| Node.js | ≥ 20 | 当前已用 22.22.2，满足 |
| JDK | 17 | Capacitor 5/6/7 构建 Android 需要 JDK 17（不是 21 也行，但 17 最稳） |
| Android SDK | API 33+ | 通过 Android Studio 安装 Platform + Build-Tools |
| Android Studio | 最新 | 提供 SDK Manager、模拟器、gradle 包装 |

环境变量（以 Windows 为例）：
```bat
set ANDROID_HOME=%LOCALAPPDATA%\Android\Sdk
set PATH=%PATH%;%ANDROID_HOME%\platform-tools;%ANDROID_HOME%\cmdline-tools\latest\bin
```
验证：`adb --version` 与 `java -version` 都能正常输出即就绪。

## 二、本仓库已完成的部分（无需重复）

1. 已安装 Capacitor 依赖：`@capacitor/core`、`@capacitor/cli`、`@capacitor/android`（在 `frontend/node_modules`）。
2. 已创建 `capacitor.config.ts`：`appId=com.personalassistant.app`、`appName=Personal Assistant`、`webDir=dist`。
3. 已改造 `src/api.ts`：Web 端走相对路径 `/api`（Vite 代理），native 端自动切换为真实后端地址（见第三节）。
4. 已添加 `frontend/.gitignore`（忽略 `node_modules`、`dist`、android 构建产物等）。

## 三、后端地址（关键，务必看懂）

手机上的 `localhost` 是**手机自己**，不是运行后端的电脑。因此前端在 native 下不能再用 `/api`，必须指向真实后端：

- **Android 模拟器**：默认 `http://10.0.2.2:8000`（Android 保留地址，指向宿主机）。`api.ts` 已把此作为 native 默认值。
- **真机 / 局域网**：构建前注入电脑的局域网 IP：
  ```bat
  set VITE_API_URL=http://192.168.1.50:8000
  npm run build
  npx cap sync
  ```
  把 `192.168.1.50` 换成你电脑实际的内网 IP（`ipconfig` 查 IPv4）。
- 后端必须先在本机跑起来（`./run.sh` 或 `uvicorn app.main:app`），且防火墙允许 8000 端口入站（真机需与电脑同一 Wi-Fi）。

## 四、首次生成并运行 APK

```bat
cd frontend
npm run build            # 1. 产出 dist/
npx cap add android      # 2. 生成 android/ 原生工程（只需执行一次）
npx cap sync             # 3. 把 dist/ 同步进 android 工程
npx cap open android     # 4. 用 Android Studio 打开
```
在 Android Studio 里选模拟器或真机，点 ▶ Run；或 `Build → Build Bundle(s) / APK(s) → Build APK(s)` 产出 `app-debug.apk`。

## 五、日常联调（热重载）

```bat
npx cap run android --livereload
```
前端改完会自动重建并同步到模拟器，无需手动 build + sync。

## 六、数据如何共享

后端记忆存在 PostgreSQL，按 `user_id` 隔离。Web 与 Android 只要：
- 指向**同一个后端地址**；
- 使用**同一个 `user_id`**（前端当前写死 `web-user-1`，移动端如需独立身份可改 `USER_ID` 常量）；

就自动共享同一份长期记忆，**无需任何额外同步逻辑**。

## 七、常见问题

| 现象 | 原因 | 解决 |
|---|---|---|
| App 打开白屏 / 转圈 | native 后端地址连不上 | 确认 `VITE_API_URL` 正确、后端在跑、同一局域网、防火墙放行 8000 |
| `npx cap` 报 JAVA_HOME 错误 | 没装 JDK 或版本不对 | 装 JDK 17 并设 `JAVA_HOME` |
| `cap sync` 报 SDK 找不到 | `ANDROID_HOME` 未设 | 按第一节设置环境变量 |
| 真机连不上后端 | 手机用流量/不同网段 | 手机和电脑必须同一 Wi-Fi；或电脑开热点 |
