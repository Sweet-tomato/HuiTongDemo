# 慧瞳净界 demo 一键启动（Windows PowerShell）
# 用法：
#   .\start.ps1                    # 本机 8020，仅回环
#   .\start.ps1 -Port 8030
#   .\start.ps1 -Lan               # 监听 0.0.0.0，手机可用 http://<IP>:8020 访问控制台
#   .\start.ps1 -Lan -Tls          # 监听 0.0.0.0 + HTTPS 8443，手机可用摄像头（/live）
# 说明：浏览器只在安全上下文（localhost 或受信任的 HTTPS）下允许 getUserMedia，
#       手机走局域网 IP 时必须用 -Tls，否则只能使用 /live 的「拍照识别」降级路径。
param(
    [int]$Port = 8020,
    [switch]$Install,
    [switch]$Lan,
    [switch]$Tls,
    [string]$CertDir = ""
)

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot
$reqFile = Join-Path $PSScriptRoot "requirements.txt"

function Fail($msg) {
    Write-Host ""
    Write-Host "启动失败：$msg" -ForegroundColor Red
    exit 1
}

function Get-LanIp {
    try {
        $cfg = Get-NetIPConfiguration |
            Where-Object { $_.IPv4DefaultGateway -ne $null -and $_.NetAdapter.Status -eq "Up" } |
            Select-Object -First 1
        if ($cfg) { return $cfg.IPv4Address.IPAddress }
    } catch { }
    return $null
}

# HTTPS 未显式指定端口时改用 8443，避免与默认的 8020 明文端口混淆
if ($Tls -and -not $PSBoundParameters.ContainsKey("Port")) { $Port = 8443 }
$bind = "127.0.0.1"
if ($Lan) { $bind = "0.0.0.0" }
$scheme = "http"
if ($Tls) { $scheme = "https" }

# 1) 端口已被占用 -> 直接打开浏览器，不重复启动
$listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    $pidOwner = ($listener | Select-Object -First 1).OwningProcess
    $proc = Get-Process -Id $pidOwner -ErrorAction SilentlyContinue
    Write-Host "端口 $Port 已有服务在运行（PID $pidOwner $($proc.ProcessName)），直接打开页面。" -ForegroundColor Yellow
    Start-Process "${scheme}://127.0.0.1:$Port"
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

# 4) HTTPS：证书不存在则生成本地 CA + 服务端证书
$uvArgs = @("-m", "uvicorn", "app.main:app", "--host", $bind, "--port", $Port)
if ($Tls) {
    if (-not $CertDir) { $CertDir = Join-Path $PSScriptRoot "certs" }
    $certFile = Join-Path $CertDir "server.pem"
    $keyFile = Join-Path $CertDir "server-key.pem"
    if (-not (Test-Path $certFile) -or -not (Test-Path $keyFile)) {
        $lanIp = Get-LanIp
        Write-Host "未找到证书，正在生成到 $CertDir ..." -ForegroundColor Yellow
        $genArgs = @("tools/gen_dev_cert.py", "--out-dir", $CertDir)
        if ($lanIp) { $genArgs += @("--host", $lanIp) }
        & $py @genArgs
        if ($LASTEXITCODE -ne 0) { Fail "证书生成失败（需要 cryptography：pip install cryptography）" }
    }
    $uvArgs += @("--ssl-keyfile", $keyFile, "--ssl-certfile", $certFile)
}

Write-Host "解释器：$py" -ForegroundColor DarkGray
Write-Host "监听：${bind}:$Port（$scheme）" -ForegroundColor DarkGray
Write-Host "本机控制台：${scheme}://127.0.0.1:$Port/" -ForegroundColor Green
Write-Host "本机实时识别：${scheme}://127.0.0.1:$Port/live" -ForegroundColor Green
if ($Lan) {
    $lanIp = Get-LanIp
    if ($lanIp) {
        Write-Host "手机控制台：${scheme}://${lanIp}:$Port/" -ForegroundColor Cyan
        Write-Host "手机实时识别：${scheme}://${lanIp}:$Port/live" -ForegroundColor Cyan
        if ($Tls) {
            Write-Host "首次使用请把 $CertDir\ca.pem 安装到手机并信任（iOS 见 README「手机端实时识别」）。" -ForegroundColor Yellow
        } else {
            Write-Host "注意：HTTP 下手机浏览器会禁用摄像头，仅「拍照识别」可用；实时模式请加 -Tls。" -ForegroundColor Yellow
        }
    } else {
        Write-Host "未能自动识别局域网 IP，请用 ipconfig 查看后手动访问 ${scheme}://<IP>:$Port/" -ForegroundColor Yellow
    }
}
if (-not $Lan) {
    Write-Host "提示：手机接入请用 .\start.ps1 -Lan -Tls" -ForegroundColor Yellow
}

if (-not $Lan) { Start-Process "${scheme}://127.0.0.1:$Port" }
try {
    & $py @uvArgs
} catch {
    Fail $_.Exception.Message
}
