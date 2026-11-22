﻿# 慧瞳净界 demo 一键启动（Windows PowerShell）
# 用法：
#   .\start.ps1               # 默认 8020
#   .\start.ps1 -Port 8030
#   .\start.ps1 -Install      # 依赖缺失时自动 pip 安装
param(
    [int]$Port = 8020,
    [switch]$Install
)

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot
$reqFile = Join-Path $PSScriptRoot "requirements.txt"

function Fail($msg) {
    Write-Host ""
    Write-Host "启动失败：$msg" -ForegroundColor Red
    exit 1
}

# 1) 端口已被占用 -> 直接打开浏览器，不重复启动
$listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    $pidOwner = ($listener | Select-Object -First 1).OwningProcess
    $proc = Get-Process -Id $pidOwner -ErrorAction SilentlyContinue
    Write-Host "端口 $Port 已有服务在运行（PID $pidOwner $($proc.ProcessName)），直接打开页面。" -ForegroundColor Yellow
    Start-Process "http://127.0.0.1:$Port"
    Read-Host "按回车关闭此窗口（不影响已在运行的服务）"
    exit 0
}

# 2) 找一个能 import 本项目依赖的解释器
$candidates = @()
if (Test-Path (Join-Path $PSScriptRoot ".venv\Scripts\python.exe")) {
    $candidates += (Join-Path $PSScriptRoot ".venv\Scripts\python.exe")
}
if ($env:DSH_PYTHON -and (Test-Path $env:DSH_PYTHON)) { $candidates += $env:DSH_PYTHON }
$dshPy = Join-Path $env:USERPROFILE ".dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
if (Test-Path $dshPy) { $candidates += $dshPy }
foreach ($name in @("python", "py")) {
    $cmd = Get-Command $name -ErrorAction SilentlyContinue
    if ($cmd) { $candidates += $cmd.Source }
}

$probe = "import fastapi, uvicorn, fastapi_users, casbin, sqlalchemy, aiosqlite, onnxruntime, cv2, numpy, httpx, ortools, apscheduler, apprise"
$py = $null
foreach ($cand in $candidates) {
    & $cand -c $probe 2>$null
    if ($LASTEXITCODE -eq 0) { $py = $cand; break }
}

# 3) 没找到可用解释器 -> 视情况安装
if (-not $py) {
    $base = $candidates | Where-Object { $_ -notmatch "\.dsh" } | Select-Object -First 1
    if (-not $base) { $base = "python" }
    Write-Host "未找到已装齐依赖的 Python。将用 $base 安装依赖：" -ForegroundColor Yellow
    Write-Host "  $base -m pip install -r requirements.txt" -ForegroundColor Gray
    if (-not $Install) {
        Write-Host ""
        Write-Host "如需自动安装请执行：.\start.ps1 -Install" -ForegroundColor Yellow
        Write-Host "或手动执行上面第二条命令后重试。" -ForegroundColor Yellow
        Read-Host "按回车退出"
        exit 1
    }
    & $base -m pip install -r $reqFile
    if ($LASTEXITCODE -ne 0) { Fail "依赖安装失败，请检查网络或 pip 源" }
    & $base -c $probe 2>$null
    if ($LASTEXITCODE -ne 0) { Fail "依赖装完仍无法 import，请检查是否装了同版本 Python" }
    $py = $base
}

Write-Host "解释器：$py" -ForegroundColor DarkGray
Write-Host "正在启动：http://127.0.0.1:$Port （Ctrl+C 停止）" -ForegroundColor Green
Start-Process "http://127.0.0.1:$Port"
try {
    & $py -m uvicorn app.main:app --host 127.0.0.1 --port $Port
} catch {
    Fail $_.Exception.Message
}
