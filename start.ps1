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
$wheels = Join-Path $PSScriptRoot 'wheels'

# 0) 让 src\ 可导入：发行包不安装自身，直接把源码目录放进 sys.path。
#    这样离线安装时无需构建本地包（不依赖 setuptools/联网）。
$env:PYTHONPATH = (Join-Path $PSScriptRoot 'src')

# 1) Python 虚拟环境（默认 small 使用 sentence-transformers；优先已验证的 Python 3.12）
if (-not (Test-Path $py)) {
    $sysPython = $null; $sysArgs = @()
    foreach ($c in @(@{ e = 'py'; a = @('-3.12') }, @{ e = 'python3.12'; a = @() }, @{ e = 'python'; a = @() })) {
        $cmd = Get-Command $c.e -ErrorAction SilentlyContinue
        if ($cmd) { $sysPython = $cmd.Source; $sysArgs = $c.a; break }
    }
    if (-not $sysPython) { throw '未找到 Python，请安装 Python 3.12 并加入 PATH。' }
    Write-Host "[1/3] 创建虚拟环境 .venv（$sysPython $($sysArgs -join ' ')）..."
    & $sysPython @sysArgs -m venv $venv
    Write-Host '[2/3] 安装依赖（首次较慢，请耐心等待）...'
    $req = Join-Path $PSScriptRoot 'requirements-package.txt'
    if (Test-Path $wheels) {
        # 离线安装：使用包内预置的 wheel（需目标机 Python 版本/平台与打包机一致）
        Write-Host '     使用内置 wheels\ 离线安装...'
        & $py -m pip install --no-index --find-links $wheels -r $req
    } else {
        Write-Host '     联网安装依赖...'
        & $py -m pip install --upgrade pip
        & $py -m pip install -r $req
    }
    if ($LASTEXITCODE -ne 0) {
        Write-Warning '依赖安装失败：请确认已安装 Python 3.12（与 wheels 匹配），或联网后重试。'
    }
} else {
    Write-Host '[1/3] 复用已有虚拟环境 .venv'
}

# 2) .env
if (-not (Test-Path $envFile)) {
    Copy-Item (Join-Path $PSScriptRoot '.env.example') $envFile
    Write-Host '[2/3] 已从 .env.example 生成 .env'
}

# 读取端口 / 控制台地址（默认值）
$mcpHost = '127.0.0.1'
$mcpPort = 8001
$uiHost = '127.0.0.1'
$uiPort = 8002
$uiEnabled = $false
Get-Content $envFile | ForEach-Object {
    if ($_ -match '^\s*KNOWMCP_SERVER__HOST\s*=\s*(\S+)') { $mcpHost = $Matches[1].Trim() }
    elseif ($_ -match '^\s*KNOWMCP_SERVER__PORT\s*=\s*(\d+)') { $mcpPort = [int]$Matches[1] }
    elseif ($_ -match '^\s*KNOWMCP_UI__ENABLED\s*=\s*(true|false)') { $uiEnabled = ($Matches[1] -eq 'true') }
    elseif ($_ -match '^\s*KNOWMCP_UI__HOST\s*=\s*(\S+)') { $uiHost = $Matches[1].Trim() }
    elseif ($_ -match '^\s*KNOWMCP_UI__PORT\s*=\s*(\d+)') { $uiPort = [int]$Matches[1] }
}
# 控制台默认与 MCP 同端口（API_ON_MCP 把控制台挂在 MCP 根路径 /）；UI__ENABLED=true 时用独立端口。
if ($uiEnabled) {
    $consoleUrl = "http://${uiHost}:${uiPort}"
    $consoleLabel = $consoleUrl
} else {
    $browseHost = if ($mcpHost -in @('0.0.0.0', '::', '')) { '127.0.0.1' } else { $mcpHost }
    $consoleUrl = "http://${browseHost}:${mcpPort}/"
    $consoleLabel = "$consoleUrl  （与 MCP 同端口）"
}

Write-Host '[3/3] 启动 KnowMCP（按 Ctrl+C 停止）'
Write-Host "  MCP     : http://localhost:$mcpPort/sse"
Write-Host "  Console : $consoleLabel"
Write-Host ''

if ($DryRun) {
    Write-Host 'DryRun 完成：环境就绪，未启动服务。'
    exit 0
}

$running = $null
try { $running = Get-NetTCPConnection -LocalPort $mcpPort -State Listen -ErrorAction SilentlyContinue } catch { }
if ($running) {
    Write-Host "检测到服务已在运行（端口 $mcpPort）。直接打开控制台，不重复启动。"
    if (-not $NoBrowser) { Start-Process $consoleUrl }
    exit 0
}

# 内置 HF 模型缓存（分发包内 models\hf）：检测到则离线加载 bge-small 等，无需联网（须在 seed demo 之前设置）
$bundledHf = Join-Path $PSScriptRoot 'models\hf'
if (Test-Path $bundledHf) {
    $env:HF_HOME = (Resolve-Path $bundledHf).Path
    $env:HF_HUB_OFFLINE = '1'
    Write-Host "使用内置模型缓存：$env:HF_HOME"
}

# 首次运行：若还没有索引数据且有内置 sample，自动 seed 一个 demo 集合（有数据可直接搜）
$vectors = Join-Path $PSScriptRoot 'data\vectors.db'
$sampleDir = Join-Path $PSScriptRoot 'sample'
if ((-not (Test-Path $vectors)) -and (Test-Path $sampleDir)) {
    Write-Host '首次运行：用内置 sample\ 建立 demo 集合（需加载模型，约 10–30 秒）...'
    & $py (Join-Path $PSScriptRoot 'scripts\seed_demo.py')
}

if (-not $NoBrowser) {
    Start-Process powershell -WindowStyle Hidden -ArgumentList `
        '-NoProfile', '-Command', "Start-Sleep -Seconds 3; Start-Process '$consoleUrl'"
}

& $py -m knowmcp.server
