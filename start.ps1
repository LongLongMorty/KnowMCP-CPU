# KnowMCP 快捷启动（Windows PowerShell）
# 用法:  .\start.ps1            正常启动并自动打开浏览器
#        .\start.ps1 -NoBrowser 只启动服务
#        .\start.ps1 -DryRun    仅检查环境并打印信息
param(
    [switch]$NoBrowser,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

$venv = Join-Path $PSScriptRoot '.venv'
$py = Join-Path $venv 'Scripts\python.exe'
$envFile = Join-Path $PSScriptRoot '.env'

# 1) Python 虚拟环境
if (-not (Test-Path $py)) {
    $sysPython = (Get-Command python -ErrorAction SilentlyContinue).Source
    if (-not $sysPython) { $sysPython = (Get-Command py -ErrorAction SilentlyContinue).Source }
    if (-not $sysPython) { throw '未找到 Python，请安装 Python 3.11+ 并加入 PATH。' }
    Write-Host '[1/3] 创建虚拟环境 .venv ...'
    & $sysPython -m venv $venv
    Write-Host '[2/3] 安装依赖（首次较慢，请耐心等待）...'
    & $py -m pip install --upgrade pip
    & $py -m pip install -e '.[all]'
} else {
    Write-Host '[1/3] 复用已有虚拟环境 .venv'
}

# 2) .env
if (-not (Test-Path $envFile)) {
    Copy-Item (Join-Path $PSScriptRoot '.env.example') $envFile
    Write-Host '[2/3] 已从 .env.example 生成 .env'
}

# 读取端口（默认值）
$mcpPort = 8001
$uiHost = '127.0.0.1'
$uiPort = 8002
Get-Content $envFile | ForEach-Object {
    if ($_ -match '^\s*KNOWMCP_SERVER__PORT\s*=\s*(\d+)') { $mcpPort = [int]$Matches[1] }
    elseif ($_ -match '^\s*KNOWMCP_UI__HOST\s*=\s*(\S+)') { $uiHost = $Matches[1].Trim() }
    elseif ($_ -match '^\s*KNOWMCP_UI__PORT\s*=\s*(\d+)') { $uiPort = [int]$Matches[1] }
}
$uiUrl = "http://${uiHost}:${uiPort}"

Write-Host '[3/3] 启动 KnowMCP（按 Ctrl+C 停止）'
Write-Host "  MCP : http://localhost:$mcpPort/sse"
Write-Host "  UI  : $uiUrl"
Write-Host ''

if ($DryRun) {
    Write-Host 'DryRun 完成：环境就绪，未启动服务。'
    exit 0
}

$running = $null
try { $running = Get-NetTCPConnection -LocalPort $mcpPort -State Listen -ErrorAction SilentlyContinue } catch { }
if ($running) {
    Write-Host "检测到服务已在运行（端口 $mcpPort）。直接打开控制台，不重复启动。"
    if (-not $NoBrowser) { Start-Process $uiUrl }
    exit 0
}

# 分发包内置模型缓存：检测到 models\hf 时离线加载 BGE-M3（无需访问 HuggingFace）
$bundledHf = Join-Path $PSScriptRoot 'models\hf'
if (Test-Path $bundledHf) {
    $env:HF_HOME = (Resolve-Path $bundledHf).Path
    $env:HF_HUB_OFFLINE = '1'
    Write-Host "使用内置模型缓存：$env:HF_HOME"
}

if (-not $NoBrowser) {
    Start-Process powershell -WindowStyle Hidden -ArgumentList `
        '-NoProfile', '-Command', "Start-Sleep -Seconds 3; Start-Process '$uiUrl'"
}

& $py -m knowmcp.server
