# Cross-encoder 降本试验：候选数 / facts-only / ONNX INT8

## 结论

- **候选数 20→10 无损**：dev_tune 最终不变，检索耗时约减半。
- **只对 facts 开 CE 不成立**：dev_tune 最终能靠 E3 追平，但 parity 明显下降。
- **ONNX INT8 是当前最优候选**：dev/parity 质量与 PyTorch CE 持平，单次检索从约 4.7s 降到约 1.1s，模型 1.06GB→266MB。
- 仍是 eval-only 验证；产品代码尚未接入 ONNX provider。

## 实验设置

- 模型：`BAAI/bge-reranker-base`
- 组合：keyword hybrid + cross-encoder
- 候选：`candidate_multiplier=4`（20 个）→ `2`（10 个）
- ONNX：`onnxruntime` CPU，INT8 dynamic quantization
- Reader：reader-v3 + E3/E4
- 调参只用 dev_tune；parity 做回归；未用 blind-v2

## 结果

### dev_tune（17 题/56 选项）

| 配置 | 选项 acc | macro-F1 | 答案 exact | micro-F1 | ms/检索调用 |
| --- | ---: | ---: | ---: | ---: | ---: |
| PyTorch CE，候选 20（m4） | 89.3% | 90.8% | 11/14 | 95.4% | 4804.6 |
| **PyTorch CE，候选 10（m2）** | **89.3%** | **92.1%** | **11/14** | **95.4%** | **2251.2** |
| facts-only CE，候选 10 | 89.3% | 92.1% | 11/14 | 95.4% | **538.2** |
| ONNX FP32，候选 10 | 89.3% | 92.1% | 11/14 | 95.4% | 1824.7 |
| **ONNX INT8，候选 10** | **89.3%** | **92.1%** | **11/14** | **95.4%** | **1153.8** |

### parity（40 题/128 选项）

| 配置 | 选项 acc | macro-F1 | 答案 exact | micro-F1 | ms/检索调用 |
| --- | ---: | ---: | ---: | ---: | ---: |
| PyTorch CE，候选 20（m4） | 86.7% | 87.3% | 20/30 | 89.4% | 4668.9 |
| facts-only CE + E3 | 84.4% | 85.3% | 19/30 | 86.8% | 481.4 |
| **ONNX INT8 + E3/E4** | **86.7%** | **87.7%** | **21/30** | **89.2%** | **1064.2** |

## 判断

### 候选数 20→10

- dev_tune 最终指标完全不变；parity 的 INT8 版本也没有退化。
- 延迟约减半，**应该作为默认候选**。
- 但候选过少可能漏召回；先用 10，保留 20 作为质量档。

### facts-only CE

- dev_tune 最终靠 E3 追平，但 parity 只有 84.4%/85.3%、19/30。
- 说明 global/docs 查询也需要 CE；只对 facts 开不够。
- 不采纳。

### ONNX INT8

- 质量与 PyTorch CE 基本持平，parity 答案还多 1 题。
- 延迟从 4.7s 降到 1.1s，模型从 1.06GB 降到 266MB。
- 不依赖 CUDA，适合纯 CPU 部署。
- **推荐作为下一步产品化候选**；需要新增 ONNX reranker provider 和模型文件。

## 复现

```powershell
# 候选 10
.\.venv\Scripts\python.exe -X utf8 .cache\reader-evidence.py --split dev_tune --keyword-hybrid --cross-encoder --candidate-multiplier 2

# ONNX INT8
.\.venv\Scripts\python.exe -X utf8 .cache\reader-evidence.py --split dev_tune --keyword-hybrid --onnx-reranker --onnx-file model.int8.onnx --candidate-multiplier 2
```

模型：

- `models/bge-reranker-base/onnx/model.onnx`
- `models/bge-reranker-base/onnx/model.int8.onnx`

## 注意

- ONNX INT8 需要 `onnxruntime` 和 `onnx`（量化时）。
- 产品化要新增 provider 配置，不能只改 eval 脚本。
- 仍要在新的 blind-v3 上复验；blind-v2 已用过，不再用于调参。
