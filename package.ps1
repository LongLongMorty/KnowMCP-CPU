# KnowMCP 分发包打包脚本（不走 GitHub；源码 + 内置 BGE-M3 模型）
# 用法:  .\package.ps1              生成 dist\KnowMCP-CPU\（源码 + models\hf）
#        .\package.ps1 -SkipModel   只打包源码（目标机能连 HuggingFace 时用）
#        .\package.ps1 -Zip         额外压成 zip（含 4.5GB 模型，较慢）
param(
    [string]$OutDir = "dist",
    [switch]$SkipModel,
    [switch]$KeepBlobs,
    [switch]$Zip
)
$ErrorActionPreference = 'Stop'
$src = $PSScriptRoot
$dist = Join-Path $src $OutDir
$dst = Join-Path $dist 'KnowMCP-CPU'

Write-Host "打包源码 -> $dst"
if (Test-Path $dst) { Remove-Item -Recurse -Force $dst }
New-Item -ItemType Directory -Path $dst -Force | Out-Null

$excludeDirs = @('.venv', 'venv', 'data', 'qdrant_data', '__pycache__', '.pytest_cache',
    '.ruff_cache', '.mypy_cache', '.git', '.claude', 'dist', 'models')
$excludeFiles = @('.env', '*.pyc')
robocopy $src $dst /E /XD $excludeDirs /XF $excludeFiles /NFL /NDL /NJH /NJS /NP | Out-Null

if (-not $SkipModel) {
    $hf = Join-Path $env:USERPROFILE '.cache\huggingface\hub\models--BAAI--bge-m3'
    if (Test-Path $hf) {
        $modelDst = Join-Path $dst 'models\hf\hub\models--BAAI--bge-m3'
        Write-Host "复制 BGE-M3 缓存（约 4.5GB，请稍候）-> $modelDst"
        New-Item -ItemType Directory -Path $modelDst -Force | Out-Null
        robocopy $hf $modelDst /E /NFL /NDL /NJH /NJS /NP | Out-Null
        # Windows 下 snapshots 内是真实文件，blobs\ 冗余 → 默认删除（体积减半）
        if (-not $KeepBlobs) {
            $blobs = Join-Path $modelDst 'blobs'
            if (Test-Path $blobs) { Remove-Item -Recurse -Force $blobs }
            Write-Host "已移除冗余 blobs（如需保留用 -KeepBlobs）"
        }
    } else {
        Write-Warning "未找到 BGE-M3 缓存：$hf（跳过；目标机需能连 HuggingFace）"
    }
}

$readme = @"
KnowMCP（CPU 本地版）分发包
==========================
环境：Windows + Python 3.11+

首次运行：
  1) 安装 Python 3.11+（安装时勾选 "Add python.exe to PATH"）
  2) 双击 start.cmd
     - 自动创建 .venv、安装依赖、启动服务并打开控制台
     - 若本包含 models\hf，会自动离线加载 BGE-M3，无需访问 HuggingFace
  3) 控制台：http://127.0.0.1:8002     MCP：http://127.0.0.1:8001/sse

注意：
  - 依赖从 pip 源安装（需能访问你的 pip 源/镜像）。
  - 默认仅本机监听；局域网访问见 docs/clients.md（需改 KNOWMCP_SERVER__HOST 与 ALLOWED_HOSTS）。
"@
Set-Content -Path (Join-Path $dst 'DIST-README.txt') -Value $readme -Encoding UTF8

if ($Zip) {
    $zip = Join-Path $dist ("KnowMCP-CPU-" + (Get-Date -Format yyyyMMdd) + ".zip")
    Write-Host "压缩 -> $zip（含模型，较大较慢）"
    Compress-Archive -Path $dst -DestinationPath $zip -Force
}

$size = (Get-ChildItem -Recurse -File $dst | Measure-Object Length -Sum).Sum / 1MB
Write-Host ("完成：{0}  总大小 {1:N0} MB" -f $dst, $size)
