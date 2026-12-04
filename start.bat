@echo off
chcp 65001 >nul
setlocal

cd /d "%~dp0"

set "PORT=%~1"
if "%PORT%"=="" set "PORT=8000"

set "PYTHON_BIN=D:\env\Python312\python.exe"
if not exist "%PYTHON_BIN%" set "PYTHON_BIN=python"

if not exist ".venv\Scripts\uvicorn.exe" (
    echo [GoVacation] 首次启动，正在创建虚拟环境并安装依赖...
    "%PYTHON_BIN%" -m venv .venv
    if errorlevel 1 (
        echo [错误] 创建虚拟环境失败，请检查 Python 路径: %PYTHON_BIN%
        pause
        exit /b 1
    )
    ".venv\Scripts\pip.exe" install -r requirements.txt
    if errorlevel 1 (
        echo [错误] 安装依赖失败，请检查网络连接。
        pause
        exit /b 1
    )
)

set "LAN_IP="
for /f "usebackq delims=" %%i in (`".venv\Scripts\python.exe" -c "import socket; s=socket.socket(2,2); s.connect(('10.255.255.255',1)); print(s.getsockname()[0]); s.close()" 2^>nul`) do set "LAN_IP=%%i"

echo ================================================
echo   GoVacation 本地服务启动中
echo   本机访问:   http://127.0.0.1:%PORT%
if not "%LAN_IP%"=="" echo   局域网访问: http://%LAN_IP%:%PORT%
if "%LAN_IP%"=="" echo   局域网访问: http://^<本机IP^>:%PORT%
echo   按 Ctrl+C 停止服务
echo ================================================
echo.

".venv\Scripts\uvicorn.exe" app.main:app --host 0.0.0.0 --port %PORT% --reload

if errorlevel 1 (
    echo.
    echo [错误] 服务异常退出。
    pause
)
endlocal
