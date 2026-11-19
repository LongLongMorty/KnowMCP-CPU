# 表格噪声评测（OCR Noise）

针对两张最容易被噪声污染的表：

- `002.pdf`：扫描件，红章盖住表头，另有手写签名和二维码。
- `084.png`：UI 截图，带排序箭头、复选框、滚动条，Price 列被裁掉一部分。

## Gold

只标注**数值单元格**，不要求整页转录：

```json
{
  "table_id": "002",
  "file": "002.pdf",
  "page": 1,
  "dpi": 200,
  "values": ["324,240,761.28", "389,165,885.12", "..."]
}
```

`084` 同理，标 5 行的 Density / Viscosity / Freezing point / Pack size / Price。

## 指标

```text
value_recall           gold 数值在 OCR 文本中出现的比例（忽略逗号）
value_exact_rate       与最近的 OCR token 数字完全一致的比例
value_near_rate        数字编辑距离 <= 2 的比例
mean_value_digit_cer   每个 gold 值到最近 OCR token 的数字 CER，再平均
numeric_token_purity   数值 token 只含数字/格式字符的比例
noise_token_rate       含箭头/复选框/几何符号/替换字符/PUA 的 token 比例
header_noise           前 20% 行中含噪声符号的行数
```

`mean_value_digit_cer` 取代了“全页数字 CER”：后者会把日期、编号、页码也算进去，
002 上会算出 1.45、084 上 4.92，完全没有意义。

## 结果

| 表 | 数值召回 | 完全一致 | 近似 | 平均数字 CER | 纯度 | 噪声 token | 表头噪声 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 002（红章/扫描） | 0.947 | 0.947 | 0.947 | 0.0175 | 1.000 | 0/117 | 0 |
| 084（UI 截图） | 1.000 | 1.000 | 1.000 | 0.0000 | 1.000 | 1/252 | 1 |

### 002

- 18/19 个数值完全正确；唯一错的是期初“流动资产合计”`1,506,179,702.51`，数字编辑距离 4。
- 红章没有把笔画混进数值单元格：`numeric_token_purity=1.000`，`noise_token=0`。
- 表头噪声 0：红章上的公司名被 OCR 当成普通中文，没有产生箭头/方框类符号。

### 084

- 24/24 个数值完全正确，数字 CER 0。
- 唯一的噪声是表头 `⇩Resistance` 里的排序箭头（U+2193），`noise_token_rate=0.004`，`header_noise=1`。
- Price 列被滚动条裁掉的值没有放进 gold，避免要求模型“猜”被裁掉的数字。

## 运行

```bash
python scripts/table_noise_eval.py \
  --gold data/multimodal_table_recognition/noise_gold/002.json

python scripts/table_noise_eval.py \
  --gold data/multimodal_table_recognition/noise_gold/084.json
```

## 产品修复

`src/knowmcp/ocr/layout.py` 的 `filter_lines` 现在会：

- 去掉 `⇩ ⇧ ⇅ ⇄ ⇆ ▲ ▼ ☑ ☐ ✓ ✔ ✗ ✘`、箭头/几何/复选框区间、U+FFFD 和 PUA 字符；
- 保留 `$ ￥ € £`（它们是 Price/金额列的单位，不是噪声）。

修复后 `084` 的 `⇩Resistance` 变成 `Resistance`，`arrow` 从 1 个 token 降到 0；数值纯度仍为 1.000。

## 结论

这两张表的主要风险不是“红章/箭头把数字读错”，而是：

1. 扫描件的**合计行**仍可能错几位（002 的 1,506,179,702.51）。
2. UI 的排序箭头会被当成正文字符（084 的 `⇩`），需要在清洗阶段过滤。

下一步可以把 `⇩ ⇧ ⇅ ▲ ▼ ☑` 加进 `filter_lines` 的符号过滤，并用更多扫描件验证合计行的数字 CER。
