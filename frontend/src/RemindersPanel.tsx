import { useEffect, useState } from 'react'
import {
  fetchReminders,
  createReminder,
  deleteReminder,
  ackReminder,
  type ReminderItem,
} from './api'

interface Props {
  onClose: () => void
}

function fmt(iso: string): string {
  // 后端返回的是本地时间字符串，直接展示即可
  const d = new Date(iso.replace(' ', 'T'))
  if (isNaN(d.getTime())) return iso
  return d.toLocaleString()
}

export default function RemindersPanel({ onClose }: Props) {
  const [items, setItems] = useState<ReminderItem[]>([])
  const [content, setContent] = useState('')
  const [minutes, setMinutes] = useState(10)
  const [err, setErr] = useState<string | null>(null)

  const reload = () => {
    fetchReminders()
      .then(setItems)
      .catch((e) => setErr(e.message))
  }

  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(reload, [])

  const add = async () => {
    const text = content.trim()
    if (!text) return
    const fireAt = new Date(Date.now() + minutes * 60_000)
      .toISOString()
      .slice(0, 19)
      .replace('T', ' ')
    try {
      await createReminder(text, fireAt)
      setContent('')
      setErr(null)
      reload()
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    }
  }

  const remove = async (id: number) => {
    try {
      await deleteReminder(id)
      reload()
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    }
  }

  return (
    <div className="drawer-mask" onClick={onClose}>
      <div className="drawer" onClick={(e) => e.stopPropagation()}>
        <div className="drawer-head">
          <div>
            <strong>提醒</strong>
            <span className="tag">阶段6</span>
          </div>
          <button className="icon-btn" onClick={onClose}>
            关闭
          </button>
        </div>

        <div className="drawer-body">
          <div className="rem-form">
            <input
              className="rem-input"
              placeholder="提醒内容，如：喝水 / 开会"
              value={content}
              onChange={(e) => setContent(e.target.value)}
            />
            <div className="rem-row">
              <span>分钟后</span>
              <input
                className="rem-min"
                type="number"
                min={1}
                value={minutes}
                onChange={(e) => setMinutes(Math.max(1, Number(e.target.value) || 1))}
              />
              <button className="rem-add" onClick={add} disabled={!content.trim()}>
                添加
              </button>
            </div>
          </div>

          {err && <div className="error-bar">{err}</div>}

          {items.length === 0 && (
            <div className="empty">还没有提醒。也可以在聊天里直接说「10分钟后提醒我…」。</div>
          )}
          {items.map((r) => {
            const pending = !!r.fired_at && !r.done
            return (
              <div className={`mem-item${pending ? ' pending' : ''}`} key={r.id}>
                <div className="mem-text">
                  <div>{r.content}</div>
                  <div className="rem-when">
                    {pending ? '🔔 已触发 · 待确认 · ' : '⏰ '}
                    {fmt(r.fire_at)}
                  </div>
                </div>
                <div className="rem-actions">
                  {pending && (
                    <button
                      className="icon-btn"
                      onClick={async () => {
                        try {
                          await ackReminder(r.id)
                          reload()
                        } catch (e) {
                          setErr(e instanceof Error ? e.message : String(e))
                        }
                      }}
                    >
                      确认
                    </button>
                  )}
                  <button
                    className="icon-btn danger"
                    title="删除"
                    onClick={() => remove(r.id)}
                  >
                    删除
                  </button>
                </div>
              </div>
            )
          })}
        </div>

        <div className="drawer-foot">
          提醒到点后，即使你没在聊天，也会通过实时通道主动弹出来。
        </div>
      </div>
    </div>
  )
}
