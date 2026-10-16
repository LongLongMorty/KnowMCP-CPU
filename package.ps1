# KnowMCP 分发包打包脚本（源码 + 内置 bge-small 模型 + 示例语料）
# 用法:
#   .\package.ps1                 生成 dist\KnowMCP-CPU\（源码 + models\hf 的 bge-small 快照 + sample）
#   .\package.ps1 -Zip            额外压成 dist\KnowMCP-CPU-YYYYMMDD.zip
#   .\package.ps1 -Wheels         额外把依赖 wheel 下到包内 wheels\（目标机可离线安装）
#   .\package.ps1 -IncludeGGUF    额外打包 models\gguf\*.gguf（llama-cpp 质量档，较大）
#   .\package.ps1 -SkipModel      不打包任何模型（目标机需联网下载）
param(
    [string]$OutDir = "dist",
    [switch]$Zip,
    [switch]$Wheels,
    [switch]$SkipModel,
    [switch]$IncludeGGUF,
    [switch]$IncludeQ8
)
$ErrorActionPreference = 'Stop'
$src = $PSScriptRoot
$dist = Join-Path $src $OutDir
$dst = Join-Path $dist 'KnowMCP-CPU'

Write-Host "打包源码 -> $dst"
if (Test-Path $dst) { Remove-Item -Recurse -Force $dst }
New-Item -ItemType Directory -Path $dst -Force | Out-Null

# 只备份「源码 + 文档 + 配置模板 + 示例语料」；排除运行期数据 / 虚拟环境 / 大测试语料 / 开发用目录。
# 说明：面向非技术用户的交付包，剔除本机开发遗留（测试语料、单测、内部工作稿、编辑器/CI 配置）。
$excludeDirs = @('.venv', 'venv', 'data', 'qdrant_data', '__pycache__', '.pytest_cache',
    '.ruff_cache', '.mypy_cache', '.git', '.github', '.claude', '.mcp',
    'dist', 'models', 'test', 'tests', 'wheels', '408-main')
$excludeFiles = @('.env', '*.pyc', 'opencode.json', 'test_cpu.py', 'start-cpu.sh',
    'requirements-dev.txt', 'requirements-full.txt', 'requirements.txt',
    'chunk_optimization_report.md',
    '1010工作.md', '1012工作.md', '工作1008.md',
    '本地知识库 MCP 项目审查指南.md', '真实业务约定与约束.md',
    '项目审查报告1010.md', '真实业务测试集测试结果.md')
robocopy $src $dst /E /XD $excludeDirs /XF $excludeFiles /NFL /NDL /NJH /NJS /NP | Out-Null

# 内置模型：默认打包 bge-small-zh-v1.5 的 HF 快照（start.ps1 会设 HF_HOME 离线加载）
if (-not $SkipModel) {
    $hfSrc = Join-Path $env:USERPROFILE '.cache\huggingface\hub\models--BAAI--bge-small-zh-v1.5'
    if (Test-Path $hfSrc) {
        $hfDst = Join-Path $dst 'models\hf\hub\models--BAAI--bge-small-zh-v1.5'
        Write-Host "复制 bge-small HF 快照 -> $hfDst"
        New-Item -ItemType Directory -Path $hfDst -Force | Out-Null
        robocopy $hfSrc $hfDst /E /NFL /NDL /NJH /NJS /NP | Out-Null
        # Windows 下 snapshots 内是真实文件，blobs\ 冗余 → 删除（体积减半）
        $blobs = Join-Path $hfDst 'blobs'
        if (Test-Path $blobs) { Remove-Item -Recurse -Force $blobs }
        # 优先 safetensors：同目录若已有 model.safetensors，删掉冗余的 pytorch_model.bin
        Get-ChildItem $hfDst -Recurse -Filter 'pytorch_model.bin' -ErrorAction SilentlyContinue | ForEach-Object {
            if (Test-Path (Join-Path $_.DirectoryName 'model.safetensors')) { Remove-Item -Force $_.FullName }
        }
    } else {
        Write-Warning "未找到 bge-small 缓存：$hfSrc（目标机需联网下载一次，或用 -SkipModel）"
    }

    if ($IncludeGGUF -or $IncludeQ8) {
        $ggufSrc = Join-Path $src 'models\gguf'
        if (Test-Path $ggufSrc) {
            $ggufFiles = Get-ChildItem $ggufSrc -Filter *.gguf |
                Where-Object { $IncludeQ8 -or $_.Name -notmatch 'Q8_0' }
            if ($ggufFiles) {
                $ggufDst = Join-Path $dst 'models\gguf'
                New-Item -ItemType Directory -Path $ggufDst -Force | Out-Null
                foreach ($f in $ggufFiles) {
                    Write-Host ("复制 GGUF -> {0} ({1:N0} MB)" -f $f.Name, ($f.Length / 1MB))
                    Copy-Item $f.FullName (Join-Path $ggufDst $f.Name) -Force
                }
            }
        } else {
            Write-Warning "未找到 models\gguf（先 python scripts\fetch_model.py）"
        }
    }
}

# 可选：把依赖 wheel 下到包内，目标机首次运行可离线安装。
# 注意 wheel 与「构建机 Python 版本 + 平台」绑定：本脚本按 CPython 3.12 / win_amd64 下载，
# 目标机也需用 Python 3.12（否则离线安装会因版本不匹配失败）。
if ($Wheels) {
    $req = Join-Path $src 'requirements-package.txt'
    # 持久缓存：放到仓库根 wheels\（.gitignore 已忽略），下载失败或重复打包时无需重新下载。
    $whlCache = Join-Path $src 'wheels'
    # 必须用 CPython 3.12 下载，否则 wheel 版本/平台与目标机不匹配。
    # 优先用项目自带 .venv（已确认是 3.12），其次 python3.12/py。
    $venvPy = Join-Path $src '.venv\Scripts\python.exe'
    if (Test-Path $venvPy) {
        $py = $venvPy
    } else {
        $cmd = Get-Command python3.12 -ErrorAction SilentlyContinue
        if (-not $cmd) { $cmd = Get-Command py -ErrorAction SilentlyContinue }
        if (-not $cmd) { throw '未找到 Python 3.12，无法下载匹配的 wheels' }
        $py = $cmd.Source
    }
    Write-Host "使用 Python 下载 wheels：$py"
    & $py -c "import sys; assert sys.version_info[:2]==(3,12), 'need 3.12, got %s' % (sys.version,)"
    if ($LASTEXITCODE -ne 0) { throw '打包机 Python 不是 3.12，wheels 会与目标机不匹配' }

    if ((Get-ChildItem $whlCache -Filter *.whl -ErrorAction SilentlyContinue | Measure-Object).Count -gt 0) {
        Write-Host "复用 wheel 缓存 $whlCache（跳过下载；如需重下先删除该目录）"
    } else {
        New-Item -ItemType Directory -Force -Path $whlCache | Out-Null
        Write-Host "下载依赖 wheel -> $whlCache（较慢，取决于网络，约 0.3-0.7 GB）"
        $ok = $false
        # 多个源依次尝试，规避单镜像中途断流（ChunkedEncodingError）。
        foreach ($index in @($null, 'https://pypi.tuna.tsinghua.edu.cn/simple', 'https://pypi.org/simple')) {
            $pipArgs = @('-m', 'pip', 'download', '--retries', '5', '-d', $whlCache, '-r', $req)
            if ($index) { $pipArgs += @('-i', $index, '--no-cache-dir') }
            Write-Host ("    源：{0}" -f ($(if ($index) { $index } else { '默认(pip 配置)' })))
            & $py @pipArgs
            if ($LASTEXITCODE -eq 0) { $ok = $true; break }
            Write-Warning "该源下载失败，换源重试…"
        }
        if (-not $ok) { throw 'pip download 失败（已尝试多个源），请检查网络后重试' }
        $sdist = Get-ChildItem $whlCache -File | Where-Object { $_.Extension -ne '.whl' }
        if ($sdist) {
            Write-Warning ("以下依赖没有 wheel，仅有源码包，目标机离线安装可能需要编译工具：" +
                (($sdist | Select-Object -ExpandProperty Name) -join ', '))
        }
    }

    # 一致性校验：缓存必须能离线满足 requirements-package.txt，否则目标机
    # start.ps1 的 `pip install --no-index` 会整条失败、什么都装不上。
    # --ignore-installed 是关键：否则 pip 会把"打包机已装好的包"算作满足，
    # 即使它的 wheel 并不在缓存里，校验也会假通过。
    Write-Host "校验 wheel 缓存是否离线满足 requirements-package.txt …"
    & $py -m pip install --dry-run --ignore-installed --no-index --find-links $whlCache -r $req --quiet
    if ($LASTEXITCODE -ne 0) {
        throw 'wheels\ 缓存与 requirements-package.txt 不一致（可能有新增/变更依赖）。请删除 wheels\ 后重新打包。'
    }
    Write-Host "    校验通过"

    $whlDst = Join-Path $dst 'wheels'
    New-Item -ItemType Directory -Path $whlDst -Force | Out-Null
    robocopy $whlCache $whlDst /E /NFL /NDL /NJH /NJS /NP | Out-Null
    Write-Host ("wheel 数量：{0}" -f (Get-ChildItem $whlDst -Filter *.whl | Measure-Object).Count)
}

$offlineLine = if ($Wheels) {
    "  - 本包已内置依赖（wheels\ 目录），首次运行【无需联网】。"
} else {
    "  - 本包【未】内置依赖，首次运行需联网（或用 -Wheels 重新打包以离线安装）。"
}
$readme = @"
KnowMCP（CPU 本地版）分发包 —— 非技术用户使用步骤
=================================================
这是运行在你电脑本地的资料检索工具，可离线使用。
更详细的图文说明见本文件夹内的：使用说明.md

【第一步】安装 Python 3.12（只做一次）
  1. 打开 https://www.python.org/downloads/windows/ ，下载 "Windows installer (64-bit)" 3.12.x
  2. 安装时务必勾选 "Add python.exe to PATH"，再一路"下一步"
  （电脑已装 Python 3.12 可跳过）

【第二步】解压并启动
  1. 解压本压缩包到一个文件夹（路径尽量不含空格/中文，例如 D:\KnowMCP）
  2. 双击 start.cmd
  3. 首次运行会自动准备环境（约几分钟），完成后自动打开浏览器控制台
  4. 若浏览器没有自动打开，手动访问：http://127.0.0.1:8001/

【第三步】试用
  - 本包内置了示例资料（sample\），首次启动会自动建立一个 demo 知识库，可直接搜索
  - 想使用自己的资料：见 使用说明.md 的"创建一个知识库 / 上传资料"

环境要求：
  - Windows 10/11 64 位 + Python 3.12（64 位）；建议内存 16GB，无需独立显卡
$offlineLine
  - 运行期间请保留启动窗口；关闭该窗口即停止服务

地址：
  - 控制台：http://127.0.0.1:8001/
  - 连接 AI 助手（可选/进阶）：http://127.0.0.1:8001/mcp （见 使用说明.md 第七章）

说明：
  - 默认只在本机（127.0.0.1）监听；局域网访问需改配置并设置访问令牌（见 docs\clients.md）
  - 资料与向量库保存在 data\ 目录，与程序分离，可整体删除重建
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
