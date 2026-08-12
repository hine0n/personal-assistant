#!/usr/bin/env bash
# 个人助手后端启动脚本（Git Bash / Linux / macOS）
set -e

cd "$(dirname "$0")"

# 若本机有 docker，则启动 PostgreSQL 并等待端口就绪
if command -v docker >/dev/null 2>&1; then
  docker compose up -d
  echo "⏳ 等待 PostgreSQL 就绪…"
  for i in $(seq 1 30); do
    if (exec 3<>/dev/tcp/localhost/5432) 2>/dev/null; then
      exec 3>&- 3<&-
      echo "✅ PostgreSQL 已就绪"
      break
    fi
    sleep 1
  done
fi

# 激活虚拟环境
if [ -d "venv/Scripts" ]; then
  # Windows (Git Bash)
  source venv/Scripts/activate
elif [ -d "venv/bin" ]; then
  source venv/bin/activate
fi

exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
