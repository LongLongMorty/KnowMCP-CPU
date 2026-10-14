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

## 3. 索引 1000 文件（预计耗时）

### 本地 Agent 主演示流程

1. 启动服务，确认 `health` 的 embedding 已加载；提前准备模型缓存，演示当天不临时下载。
2. 在本地 Agent 连接 `/mcp` 或 `/sse`；服务升级后重连，让工具列表包含 `read_context`。
3. 展示已有集合的 `search`，引用结果 `citation` 中的来源与页码；片段不够时调用 `read_context` 补齐上下文。
4. 在授权后导入小目录，拿到 `task_id`，按 `poll_after_seconds` 轮询；结束后检查 `outcome` 和 `summary.errors`，再检索新增资料。
5. 演示修改文件后 `sync`，以及证据不足时 Agent 如何说明限制。Web 控制台作为调试辅助。

已提交文件可能在任务结束前可搜索，不能据此宣布整批完成。重启后 `interrupted` 不会自动续跑，按需增量重试。完整调用协议见 [Agent 提示词](docs/agent-prompt.md)。

### 性能预估

**实测（24 核，`bge-small-zh-v1.5`，sentence-transformers）：** 以下为 OCR 关闭时整库耗时，不能作为独立嵌入阶段测量；
**整库平均约 0.02 秒/块**（312MB / 2301 块约 **45 秒**）；需要 OCR 的页每页 3.5–11 秒；向量库写入可忽略。
> 对比：质量档 `Qwen3-Embedding Q4` 约 **0.2–1.0 秒/块（慢 ~30×）**，但真实集 top-1 更高。详见 [`真实业务测试集测试结果.md`](真实业务测试集测试结果.md)。

**估算公式：** 总耗时 ≈ 块数 × 0.02 秒 + 需要 OCR 的页数 × 约 8 秒 ÷ 解析并发数

| 场景 | 估算块数 | 预计耗时（不含 OCR，24 核） |
|--------|---------|---------|
| 100 个普通文档 | 约 1,800 | 约 40 秒 |
| 500 个普通文档 | 约 9,000 | 约 3.5 分钟 |
| 1000 个普通文档 | 约 18,000 | **约 7 分钟** |

> 以上是 24 核机器；`bge-small`（torch）随核数下降，11 代 i5（4–6 核）约 ×2–3，即 1000 个普通文档约 15–25 分钟；
> 含大量扫描/图片页时以 OCR 为主，会明显更久。**演示用默认（bge-small）即可**，建库快、查询 ~8ms。

块数按测试语料平均每文件约 18 块（`chunk_size=1000`）估算，实际差异很大。正式测试前可以先用
`python scripts/test_pdf_quality.py <文件夹>` 看看 PDF 的页数和是否需要 OCR，或者先索引一个子目录，按实际速度外推。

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
3. ✅ 检索延迟主要是查询 embedding（默认 `bge-small` 约 8ms；`bge-base` 约 20ms；`Qwen3 Q4` 约 70ms）；向量库本身 10 万块约 9ms，规模不是瓶颈

---

## 8. 演示要点

### 展示功能
1. ✅ **多格式支持**：展示 PDF、Word、Excel、代码等不同文件的索引
2. ✅ **检索准确性**：用具体问题测试，展示前 5 个结果
3. ✅ **性能指标**：展示查询延迟（~70ms）、索引速度
4. ✅ **并发能力**：索引期间进行检索，展示优先级调度效果
5. ✅ **Web 控制台**：展示可视化界面和操作便利性

### 准备话术
- "这是纯 CPU 版本，不需要 GPU；默认模型 bge-small-zh-v1.5（512 维，sentence-transformers），约 0.1GB"
- "索引约 0.02 秒/块（24 核；312MB 语料约 45 秒），查询约 8ms；需要 OCR 的页另算。追求质量可切 Qwen3-Embedding GGUF（建库慢 ~30×）"
- "向量库是内嵌 SQLite，10 万块检索约 9ms，不需要额外的数据库服务"
- "检索延迟约 8ms，支持实时检索"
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
