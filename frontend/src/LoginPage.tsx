import { useState } from 'react'
import { login, register, validateCredentials, type AuthUser } from './auth'

/**
 * 登录 / 注册页。
 *
 * 后端两个接口都会在成功时直接返回令牌，所以注册完不用再登录一次。
 */
export default function LoginPage({
  onSuccess,
}: {
  onSuccess: (user: AuthUser) => void
}) {
  const [mode, setMode] = useState<'login' | 'register'>('login')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async () => {
    if (busy) return
    const name = username.trim()

    if (mode === 'register') {
      // 注册才做格式校验：登录要宽松，免得把规则收紧前建的老账号挡在门外
      const invalid = validateCredentials(name, password)
      if (invalid) {
        setError(invalid)
        return
      }
    } else if (!name || !password) {
      setError('请输入用户名和密码')
      return
    }

    setBusy(true)
    setError(null)
    try {
      const user = mode === 'login' ? await login(name, password) : await register(name, password)
      onSuccess(user)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const onKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') submit()
  }

  const switchMode = () => {
    setMode((m) => (m === 'login' ? 'register' : 'login'))
    setError(null)
  }

  return (
    <div className="auth-page">
      <div className="auth-card">
        <h1 className="auth-title">个人助手</h1>
        <p className="auth-sub">
          {mode === 'login' ? '登录后继续你的对话与记忆' : '创建账号，数据仅属于你'}
        </p>

        <label className="auth-field">
          <span>用户名</span>
          <input
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            onKeyDown={onKeyDown}
            autoComplete="username"
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            placeholder="3-32 位字母、数字或 _.@-"
            disabled={busy}
          />
        </label>

        <label className="auth-field">
          <span>密码</span>
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            onKeyDown={onKeyDown}
            autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
            placeholder={mode === 'register' ? '至少 6 位' : '请输入密码'}
            disabled={busy}
          />
        </label>

        {error && <div className="auth-error">⚠️ {error}</div>}

        <button className="auth-submit" onClick={submit} disabled={busy}>
          {busy ? '请稍候…' : mode === 'login' ? '登录' : '注册并进入'}
        </button>

        <button className="auth-switch" onClick={switchMode} disabled={busy}>
          {mode === 'login' ? '还没有账号？去注册' : '已有账号？去登录'}
        </button>

        <p className="auth-note">
          {mode === 'register'
            ? '首个注册的账号会继承加鉴权之前的历史记忆与提醒。'
            : '身份由服务端签发的令牌校验，别人无法读取你的数据。'}
        </p>
      </div>
    </div>
  )
}
