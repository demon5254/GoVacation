param(
    [int]$Port = 8000
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

if (-not (Test-Path ".venv")) {
    Write-Host "创建虚拟环境 .venv ..."
    python -m venv .venv
}

& .\.venv\Scripts\pip.exe install -r requirements.txt
Write-Host "启动 GoVacation 开发服务器: http://127.0.0.1:$Port (局域网请使用本机IP:$Port)"
& .\.venv\Scripts\uvicorn.exe app.main:app --host 0.0.0.0 --port $Port --reload
