# KnowMCP 分发包打包脚本（源码 + 内置 GGUF 模型 + 示例语料）
# 用法:
#   .\package.ps1                 生成 dist\KnowMCP-CPU\（源码 + models\gguf + sample）
#   .\package.ps1 -Zip            额外压成 dist\KnowMCP-CPU-YYYYMMDD.zip
#   .\package.ps1 -Wheels         额外把依赖 wheel 下到包内 wheels\（目标机可离线安装）
#   .\package.ps1 -SkipModel      不打包 GGUF（目标机需自行 scripts\fetch_model.py）
#   .\package.ps1 -IncludeQ8      同时打包 Q8_0（默认只打包默认的 Q4_K_M）
param(
    [string]$OutDir = "dist",
    [switch]$Zip,
    [switch]$Wheels,
    [switch]$SkipModel,
    [switch]$IncludeQ8
)
$ErrorActionPreference = 'Stop'
$src = $PSScriptRoot
$dist = Join-Path $src $OutDir
$dst = Join-Path $dist 'KnowMCP-CPU'

Write-Host "打包源码 -> $dst"
if (Test-Path $dst) { Remove-Item -Recurse -Force $dst }
New-Item -ItemType Directory -Path $dst -Force | Out-Null

# 只备份「源码 + 文档 + 配置模板 + 示例语料」；排除运行期数据 / 虚拟环境 / 大测试语料
$excludeDirs = @('.venv', 'venv', 'data', 'qdrant_data', '__pycache__', '.pytest_cache',
    '.ruff_cache', '.mypy_cache', '.git', '.claude', 'dist', 'models', 'test', 'wheels')
$excludeFiles = @('.env', '*.pyc')
robocopy $src $dst /E /XD $excludeDirs /XF $excludeFiles /NFL /NDL /NJH /NJS /NP | Out-Null

# 内置 GGUF 模型（默认 Q4_K_M）
if (-not $SkipModel) {
    $ggufSrc = Join-Path $src 'models\gguf'
    if (Test-Path $ggufSrc) {
        $ggufDst = Join-Path $dst 'models\gguf'
        New-Item -ItemType Directory -Path $ggufDst -Force | Out-Null
        $files = Get-ChildItem $ggufSrc -Filter *.gguf |
            Where-Object { $IncludeQ8 -or $_.Name -notmatch 'Q8_0' }
        if (-not $files) { throw "models\gguf 下没有 .gguf，先运行 python scripts\fetch_model.py" }
        foreach ($f in $files) {
            Write-Host ("复制模型 -> {0} ({1:N0} MB)" -f $f.Name, ($f.Length / 1MB))
            Copy-Item $f.FullName (Join-Path $ggufDst $f.Name) -Force
        }
    } else {
        Write-Warning "未找到 models\gguf（先 python scripts\fetch_model.py，或用 -SkipModel）"
    }
}

# 可选：把依赖 wheel 下到包内，目标机首次运行可离线安装（与构建机 Python/平台一致）
if ($Wheels) {
    $whlDst = Join-Path $dst 'wheels'
    New-Item -ItemType Directory -Path $whlDst -Force | Out-Null
    $cmd = Get-Command python3.12 -ErrorAction SilentlyContinue
    if (-not $cmd) { $cmd = Get-Command python -ErrorAction SilentlyContinue }
    if (-not $cmd) { throw '未找到 Python，无法下载 wheels' }
    $py = $cmd.Source
    Write-Host "下载依赖 wheel -> $whlDst（较慢，取决于网络）"
    & $py -m pip download -d $whlDst ".[docs,ocr,code,watch]"
    & $py -m pip download -d $whlDst llama-cpp-python `
        --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu
    Copy-Item (Join-Path $src 'pyproject.toml') $whlDst -Force
    Copy-Item (Join-Path $src 'readme.md') $whlDst -Force
}

$readme = @"
KnowMCP（CPU 本地版）分发包
==========================
内容：源码 + 内置 GGUF embedding 模型（models\gguf）+ 示例语料（sample\）

环境要求：
  - Windows + Python 3.11/3.12（默认 embedder 用 llama.cpp，需 3.11/3.12；装 Python 时勾选 "Add python.exe to PATH"）
  - 首次运行需要能访问 pip 源（或用 -Wheels 打包的 wheel 目录离线安装）

首次运行：
  双击 start.cmd
    - 自动创建 .venv（优先 Python 3.12）、安装依赖与 llama-cpp-python
    - 首次会用内置 sample\ 建一个 demo 集合（有数据可直接搜）
    - 启动服务并打开控制台
  控制台：http://127.0.0.1:8001/    MCP(SSE)：http://127.0.0.1:8001/sse

接入 agent（Claude Code / Codex / opencode 等）见 docs\clients.md。

注意：
  - 默认仅本机监听（127.0.0.1）。局域网访问需改 KNOWMCP_SERVER__HOST 并设 TOKEN（见 docs\clients.md）。
  - 数据（向量库/上传文件）在 data\，与源码分离，可整体删除重建。
"@
Set-Content -Path (Join-Path $dst 'DIST-README.txt') -Value $readme -Encoding UTF8

if ($Zip) {
    $zipPath = Join-Path $dist ("KnowMCP-CPU-" + (Get-Date -Format yyyyMMdd) + ".zip")
    Write-Host "压缩 -> $zipPath"
    Compress-Archive -Path $dst -DestinationPath $zipPath -Force
    Write-Host ("zip 大小 {0:N0} MB" -f ((Get-Item $zipPath).Length / 1MB))
}

$size = (Get-ChildItem -Recurse -File $dst | Measure-Object Length -Sum).Sum / 1MB
Write-Host ("完成：{0}  总大小 {1:N0} MB" -f $dst, $size)
