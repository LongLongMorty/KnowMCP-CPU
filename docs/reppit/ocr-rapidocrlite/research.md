# RapidOCRLite 对比调研

> **决策（2026-11-24）：不接入 RapidOCRLite。**
> 按项目商用要求，其预发布版本及权重许可证存在限制；现有 RapidOCR 保持默认。
> 本文仅保留为对比记录，第四、五节的接入建议不再作为执行计划。

## 结论

- **纯 OCR：RapidOCRLite 明显更快，中文财务页文本基本一致。**
- **表格链路：直接替换会让部分表格结构退化，不能直接上默认。**
- **不接入：商用许可限制是硬性排除条件，不作为默认或可选第二引擎。**
- **真正的 TEDS 需要人工表格 gold；本地缺少 `structure_gold`，本报告中的 TEDS 是“以当前链路为 reference”的 TEDS-like，不是准确率。**

## 测试环境

- Windows，Python 3.12
- 当前 OCR：`rapidocr-onnxruntime 1.4.4`
- 对比 OCR：`RapidOCRLite 5.0.0a16`（import 名 `rapidocr`）
- 方向分类：均关闭
- PDF 页渲染：150 DPI
- 表格后处理：项目现有 `parse_grid`，profile 按表选择
- TEDS 实现：`apted` + 自定义 Grid 树；文本节点参与 TEDS，结构节点参与 TEDS-Struct

> 注意：`RapidOCRLite` 是 5.0.0a16 预发布；`model_type="lite"` 的 Indra 权重使用修改版 OpenRAIL-M，有营收/竞品限制。本测试使用默认 PP-OCRv6 small，不涉及 lite 权重。

## 一、OCR 文本对比

### 中文财务页

| 样本 | 当前耗时 | Lite 耗时 | 字符相似度 | 说明 |
| --- | ---: | ---: | ---: | --- |
| `002.pdf` 页 1（合并资产负债表） | 2.63s | 1.43s | 0.984 | 关键数字基本一致 |
| `006.pdf` 页 1（财务报表附注） | 4.13s | 1.70s | 0.910 | 行顺序和行切分有差异 |

`002.pdf` 中两引擎都识别出：

- `324,240,761.28`
- `821,829,036.23`
- `641,913,021.54`

但 `006.pdf` 的行顺序存在差异，例如 Lite 把数字和“金融资产小计”分到了不同位置。这类差异会进入表格 grid，不能只看字符相似度。

### 图片/表格样本

| 样本 | 字符相似度 | 耗时比（Lite/当前） |
| --- | ---: | ---: |
| `010.png` | 1.000 | 0.65 |
| `020.png` | 0.976 | 0.53 |
| `012.jpg` | 0.785 | 0.56 |
| `030.png`（斯洛伐克语） | 0.351 | 0.36 |

`010.png` 文本内容几乎一致，但 Lite 把 `Day 1` 拆成两行：

```text
Day
1
```

当前引擎输出：

```text
Day 1
```

这说明 Lite 的**行框粒度**与当前链路不同，会直接影响 `parse_grid` 的列/行推断。

## 二、表格结构对比

本地没有 `structure_gold`，因此这里把**当前链路输出当作 reference**，计算：

- `TEDS-like`：结构 + 文本
- `TEDS-Struct-like`：只看结构
- `Cell F1`：当前 `table_structure_eval.py` 的单元格指标

| 表 | 当前 grid | Lite grid | TEDS-like | TEDS-Struct-like | Cell F1 |
| --- | --- | --- | ---: | ---: | ---: |
| `010.png` | 9×7，41 cells | 9×13，47 cells | 0.789 | 0.825 | 0.500 |
| `020.png` | 7×6，34 cells | 5×6，26 cells | 0.658 | 0.762 | 0.000 |
| `028.jpg` | 9×5，30 cells | 9×5，30 cells | 1.000 | 1.000 | 1.000 |
| `089.png` | 19×7，18 cells | 19×7，17 cells | 0.946 | 0.974 | 0.905 |

### 解释

- `010`：Lite 的行切分导致列数从 7 变成 13，结构明显退化。
- `020`：Lite 少识别 2 行，Cell F1 为 0，TEDS-Struct 只有 0.762。
- `028`：两引擎完全一致。
- `089`：结构接近，但少 1 个 cell，Cell F1 0.905。

### 完整表格链路耗时

| 表 | 当前 | Lite |
| --- | ---: | ---: |
| `010` | 45.7s | 43.2s |
| `020` | 4.25s | 1.84s |
| `028` | 87.5s | 84.7s |
| `089` | 1.26s | 0.60s |

纯 OCR 的 1.5–2.8× 加速，在完整表格链路上会被 grid 后处理吃掉；`010/028` 只快约 3–6%。

## 三、判断

### 适合

- 作为第二 OCR 引擎做 A/B
- 端侧安装包/依赖体积敏感
- 目标 PC 有 AVX2/AVX-512
- 纯文本 OCR 场景

### 暂不适合

- 直接替换金融客户 PC 的默认 OCR
- 不做行归一化就接入现有 `parse_grid`
- 依赖 `model_type="lite"` 商用
- 没拿到真正人工 gold 就宣称表格准确率提升

## 四、接入前必须做

1. **适配器**：当前代码使用 `rapidocr_onnxruntime` 的 tuple API；Lite 返回 `.txts/.scores/.boxes`。
2. **行归一化**：把 `Day` + `1` 这类被拆开的行合并，或使用 word/char boxes 重做 grid。
3. **表格 gold**：提供 `structure_gold`，跑真正的 TEDS / TEDS-Struct。
4. **目标机基准**：客户 PC 上测 AVX2、冷启动、并发索引、内存。
5. **许可证**：默认 PP-OCRv6 与 lite 权重分别确认；硬件厂商商用尤其注意。
6. **回归**：当前 OCR 保留为 fallback，先灰度再切换。

## 五、建议

> **决策更新（2026-11-24）：不接入 RapidOCRLite。**
> 商用许可限制优先于速度收益；现有 RapidOCR 保持默认，本文不进入接入计划。
>
> 原始对比结论仍保留：纯 OCR 速度有吸引力，但表格链路的收益目前不成立；如未来许可证条件变化，需重新评估。

## 复现

本报告使用临时 A/B 脚本完成，未修改 `src/`、默认配置或生产索引。测试安装：

```powershell
.\.venv\Scripts\python.exe -m pip install --pre --no-cache-dir RapidOCRLite
.\.venv\Scripts\python.exe -m pip install --no-cache-dir apted
```

当前环境因此多了 `RapidOCRLite`、`apted` 和 PP-OCRv6 small 模型文件；生产依赖未改。
