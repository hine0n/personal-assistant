@echo off
cd /d "%~dp0"

REM 若已安装 docker，则启动 PostgreSQL（使用 compose v2 命令）
where docker >nul 2>nul && docker compose up -d

REM 等待 PostgreSQL 端口就绪（最多 30 秒），消除启动竞态
set READY=0
for /L %%i in (1,1,30) do (
    powershell -NoProfile -Command "try { (New-Object System.Net.Sockets.TcpClient('localhost',5432)).Close(); exit 0 } catch { exit 1 }" >nul 2>nul
    if not errorlevel 1 (
        echo PostgreSQL is ready
        set READY=1
        goto :start
    )
    timeout /t 1 >nul
)
if %READY%==0 echo WARNING: PostgreSQL not ready, app may fail to start.

:start
call venv\Scripts\activate
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
pause
