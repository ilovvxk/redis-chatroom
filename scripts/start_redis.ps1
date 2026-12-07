# 启动项目内置的 Redis 5.0.14（Windows 便携版）
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$exe = Join-Path $root 'tools\redis\redis-server.exe'
if (-not (Test-Path $exe)) {
    Write-Error '未找到 tools/redis/redis-server.exe，请确认便携版 Redis 已解压到 tools/redis。'
}
$running = & (Join-Path $root 'tools\redis\redis-cli.exe') ping 2>$null
if ($running -eq 'PONG') {
    Write-Host 'Redis 已在运行。'
    exit 0
}
Start-Process -FilePath $exe -ArgumentList 'tools\redis\redis.conf' -WorkingDirectory $root -WindowStyle Hidden
Start-Sleep -Seconds 2
& (Join-Path $root 'tools\redis\redis-cli.exe') ping
Write-Host 'Redis 已启动：127.0.0.1:6379（配置见 tools/redis/redis.conf）'
