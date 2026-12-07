# 启动 Flask 应用（默认 http://127.0.0.1:5000）
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    Write-Error '未找到 .venv，请先执行：python -m venv .venv; .\.venv\Scripts\pip install -r requirements.txt'
}
Set-Location $root
& $python run.py
