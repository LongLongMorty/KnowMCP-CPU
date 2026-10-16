# Mentor 演示准备清单

## 1. 环境准备

### 系统要求
- ✅ Python **3.11/3.12**（推荐项目已验证环境；默认 small 需要 sentence-transformers / torch）
- ✅ 8 核 CPU（最低 4 核）
- ✅ 16GB 内存（最低 8GB）
- ✅ 10GB 可用磁盘空间

### 安装步骤
```bash
# 1. 克隆/解压项目
cd KnowMCP-CPU

# 2. 创建虚拟环境（用 Python 3.12）
python3.12 -m venv .venv
# Windows: .\.venv\Scripts\activate
# Linux/Mac: source .venv/bin/activate

# 3. 安装依赖（默认 small；torch 随 sentence-transformers 安装）
pip install -e ".[docs,ocr,code,watch]"
pip install sentence-transformers

# 4. 配置（演示关闭 OCR；先准备 bge-small 本地缓存）
cp .env.mentor .env
# 或手动编辑 .env
```

---

## 2. 首次启动（重要！）

```bash
# Windows
.\start.ps1

# Linux/Mac
./start-cpu.sh
```

**首次启动会发生：**
1. ✅ 在后台线程**预热本地模型**（`BAAI/bge-small-zh-v1.5`，512 维、约 0.1GB，加载约 1–2 秒；**不会自动下载**）
2. ✅ 创建数据目录（向量库 `data/vectors.db`、清单 `data/manifest.db`）
3. ✅ 启动 MCP Server (http://localhost:8001)
4. ✅ 启动 Web 控制台（默认与 MCP **同端口**：http://localhost:8001/）

> 默认 embedder 是 `bge-small-zh-v1.5`（sentence-transformers），从本地 HF 缓存/分发包内置目录加载（`LOCAL_FILES_ONLY=true`，不联网）；
> 需 Python 3.11/3.12 + `sentence-transformers`。追求检索质量可切 Qwen3-Embedding GGUF（llama.cpp，需自备 `.gguf`）。

**预期输出：**
```
[1/3] 创建虚拟环境 .venv
[2/3] 安装依赖（首次较慢，请耐心等待）
[3/3] 启动 KnowMCP（按 Ctrl+C 停止）
  MCP     : http://localhost:8001/sse
  Console : http://localhost:8001/  （与 MCP 同端口）
```

---

## 3. 索引演示与实测口径

### 本地 Agent 主演示流程

1. 启动服务，确认 `health` 的 embedding 已加载；提前准备模型缓存，演示当天不临时下载。
2. 在本地 Agent 连接 `/mcp` 或 `/sse`；服务升级后重连，让工具列表包含 `read_context`。
3. 展示已有集合的 `search`，引用结果 `citation` 中的来源与页码；片段不够时调用 `read_context` 补齐上下文。
4. 在授权后导入小目录，拿到 `task_id`，按 `poll_after_seconds` 轮询；结束后检查 `outcome` 和 `summary.errors`，再检索新增资料。
5. 演示修改文件后 `sync`，以及证据不足时 Agent 如何说明限制。Web 控制台作为调试辅助。

已提交文件可能在任务结束前可搜索，不能据此宣布整批完成。重启后 `interrupted` 不会自动续跑，按需增量重试。完整调用协议见 [Agent 提示词](docs/agent-prompt.md)。

### 性能预估

**当前默认：bge-small，480 字符 / 重叠 166 字符，并进行 tokenizer 检查。** 2026-10-16 在 408-main 全量 182 文件 / 312.4MB、8 推理线程和 4 解析进程下，预置 OCR 缓存、空嵌入缓存实测：

| 指标 | 本轮实测 |
|---|---:|
| 入库 / 块数 / 错误 | 182 文件 / 3499 块 / 0 |
| 建库时间（不含模型加载） | 126.6 秒 |
| 模型加载及预热 | 约 15 秒 |
| 查询均值 / 三轮 p95 | 16.6ms / 18.6–19.9ms |
| Hit@1 / R@5 / R@10 | 0.826 / 0.992 / 0.992 |
| tokenizer 检查累计时间 | 0.95 秒，占建库约 0.75% |

见[完整评测报告](docs/token-guard-benchmark-2026-10-16.md)。本轮不是首次 OCR 基准，`.env.mentor` 则关闭 OCR，两者条件不同；历史 45 秒和 7.7ms 属于旧 1000 字符 / OCR 关闭实验，不作为当前演示承诺。

尚未在目标 i5/16GB 或 1000 文件集上验证，不按文件数或核数直接推算固定耗时。正式演示前可用 `python scripts/test_pdf_quality.py <文件夹>` 检查页数及 OCR 需求，再用独立新 `--data-dir` 跑 `bench_index_folder.py`。已有资料升级分块设置后需强制重新索引，普通增量会跳过未变化文件；演示前等待任务完成并检查错误。

### 索引方式

#### 方式 1：Web 控制台（推荐）
1. 访问 http://localhost:8001/
2. 点击"新建知识库"
3. 输入集合名称（如 `mentor_test`）
4. 选择文件夹路径
5. 点击"开始索引"
6. 实时查看进度

#### 方式 2：命令行
```bash
python -c "
from knowmcp.app import get_app
app = get_app()
stats = app.pipeline.index_path(
    collection='mentor_test',
    path='D:/path/to/1000-files',
    force=True
)
print(f'完成：{stats.files_indexed} 文件，{stats.chunks_written} 块')
"
```

---

## 4. 监控索引进度

### 查看日志
服务日志直接打印到**启动它的终端**（stderr），没有单独的日志文件。要留存就启动时重定向：

```powershell
.\start.ps1 2>&1 | Tee-Object -FilePath data\knowmcp.out.log
```

### 健康检查
```bash
curl http://localhost:8001/api/health
```

### Web 控制台
访问 http://localhost:8001/ 查看实时进度

---

## 5. 测试检索

### Web 界面测试
1. 打开 http://localhost:8001/
2. 选择集合 `mentor_test`
3. 输入查询
4. 查看结果

### 命令行测试
```bash
python scripts/smoke_client.py
```

---

## 6. 可能遇到的问题

### 问题 1：索引很慢 / 像卡住
**原因：** 大文件（尤其扫描 PDF）解析或 embedding 很慢；单文件现已有解析超时保护，不会无限卡。
**解决：**
1. 查看启动终端输出（见 §4）。
2. 超过 `KNOWMCP_INDEXING__MAX_FILE_BYTES` 的文件会被**直接跳过**；单文件解析超过 `PARSE_TIMEOUT` 会被跳过并记入 `errors`。
3. 需要索引大文件时调大上限：`KNOWMCP_INDEXING__MAX_FILE_BYTES=104857600`（100MB）。

### 问题 2：内存占用过高
**原因：** 并发数太高或文件太大
**解决：**
```env
KNOWMCP_INDEXING__MAX_WORKERS=2  # 降低并发
KNOWMCP_EMBEDDING__BATCH_SIZE=16 # 降低批量
```

### 问题 3：某些文件跳过
**原因：** 文件类型不支持或在排除列表
**确认：**
1. 检查文件扩展名是否支持（见支持列表）
2. 检查是否在 `.git/`, `node_modules/` 等排除目录
3. 查看日志中的 `Skipped` 信息

### 问题 4：.doc/.ppt 文件失败
**原因：** 需要 LibreOffice
**解决：**
1. 安装 LibreOffice: https://www.libreoffice.org/
2. 确认 `soffice` 在 PATH 中
3. 或在 .env 中指定路径：
   ```env
   KNOWMCP_OFFICE__SOFFICE_PATH=C:/Program Files/LibreOffice/program/soffice.exe
   ```

---

## 7. 性能优化建议

### 如果索引太慢
1. ✅ 关闭 OCR（已在 .env.mentor 中关闭）
2. ✅ 提高并发数（根据 CPU 核数）
   ```env
   KNOWMCP_INDEXING__MAX_WORKERS=8
   ```
3. ✅ 排除不需要的文件类型
4. ✅ 预先清理超大文件
5. ✅ **默认已是极速档 `bge-small-zh-v1.5`**（512 维、0.1GB、查询 ~8ms、建库分钟级）——无需再改。
   若要更快/更大库，可改用 `hashing`（无模型，但检索质量差，仅演示管线）。

### 如果内存不足
1. ✅ 降低并发和批量
2. ✅ 限制文件大小
   ```env
   KNOWMCP_INDEXING__MAX_FILE_BYTES=10485760  # 10MB
   ```

### 如果检索慢
1. ✅ 检查索引期间是否在查询（优先级调度会自动优化）
2. ✅ 等待索引完成后再测试
3. ✅ 分别测量查询编码和存储检索；本轮完整查询平均 16.6ms，历史 10 万块 SQLite 单项约 9ms，不能据此认定所有规模下存储均非瓶颈

---

## 8. 演示要点

### 展示功能
1. ✅ **多格式支持**：展示 PDF、Word、Excel、代码等不同文件的索引
2. ✅ **检索准确性**：用具体问题测试，展示前 5 个结果
3. ✅ **性能指标**：展示当前机器的实际查询延迟和任务耗时，说明缓存与 OCR 条件
4. ✅ **并发能力**：索引期间进行检索，展示优先级调度效果
5. ✅ **Web 控制台**：展示可视化界面和操作便利性

### 准备话术
- "这是纯 CPU 版本，不需要 GPU；默认模型 bge-small-zh-v1.5（512 维，sentence-transformers），约 0.1GB"
- "最新 408 全量重建为 3499 块，建库约 127 秒、查询平均约 17ms；这是 8 线程、OCR 缓存预置的结果，不包含模型加载和首次 OCR"
- "向量库是内嵌 SQLite，10 万块检索约 9ms，不需要额外的数据库服务"
- "默认分块 480/166，并检查模型 token 上限；当前评测没有超限块，132 问 R@5/R@10 为 0.992"
- "支持 20+ 种文件格式，自动跳过不支持的二进制文件"
- "数据完全本地，不依赖外部服务"

---

## 9. 故障排查快速命令

```bash
# 检查服务状态
curl http://localhost:8001/api/health

# 查看最近日志：见启动终端（或按 §4 重定向到 data\knowmcp.out.log）

# 重启服务
# Ctrl+C 停止，然后重新运行 start.ps1

# 清空数据重新索引（先停服务；向量库和 manifest 要一起删，否则会把文件误判为"已索引"）
rm -f data/vectors.db* data/manifest.db*
```

---

## 10. 完成后清理（可选）

```bash
# 删除索引数据（保留代码）
rm -f data/vectors.db* data/manifest.db* data/embedding_cache.db data/ocr_cache.db

# 删除模型（默认 GGUF 放在仓库里，~0.4GB）
rm -rf models/gguf/*.gguf
```
