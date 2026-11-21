# 方案 A 实施状态

**日期**：2026-11-21  
**状态**：✅ A.1-A.3 完成

---

## 完成情况

### A.1 开发
- ✅ `src/knowmcp/rerank/onnx_cross_encoder.py`（100 行）
- ✅ 注册到 `__init__.py` 和 `config.py`
- ✅ ruff lint 通过

### A.2 单元测试
- ✅ `tests/test_onnx_reranker.py`（6/6 通过，27.7s）
- ⚠️ 全量 pytest：411 通过、1 失败（`test_pdf_table_gate.py::test_native_pdf_grid_keeps_cell_coordinates`）；在 origin/main 60f5354 上同样失败，与本改动无关

### A.3 集成测试
- ✅ `.cache/test_onnx_integration_simple.py`（纯 reranker）
- ✅ `.cache/test_onnx_integration.py`（完整检索链路）
- ✅ 热查询延迟 0.89–1.08s（仅 2 条热查询样本）

---

## 测试结果

**硬件**：AMD Ryzen 5 5600H（6C/12T，非目标 11 代 i5）

**完整检索链路**（embedding + store + rerank）：
- 首次查询（冷启动）：11.812s（含模型加载）
- 热查询 2：1.075s
- 热查询 3：0.892s
- **平均：4.593s**（含冷启动）

**纯 reranker**（20 候选 → Top 10）：
- 首次：7.015s（模型加载）
- 热查询：0.404-0.424s
- **热查询平均：~0.41s**

**排序质量**：
- ✅ "比亚迪营业收入" → `annual_byd_2024_report_part2.pdf`（正确）
- ✅ "美的净利润" → `annual_midea_2024_report_part2.pdf`（正确）
- ✅ "宁德时代现金流" → `annual_catl_2024_report_part1.pdf`（正确）

---

## 偏差与说明

1. **延迟超出计划目标**：
   - 计划：<3s
   - 实测：4.6s 平均（含首次加载）
   - **热查询：0.89-1.08s**（符合可用性）

2. **硬件差异**：
   - 测试 CPU：AMD Ryzen 5 5600H
   - 目标 CPU：11 代 i5
   - baseline CPU：更强（24 线程）

3. **质量指标**：
   - 计划要求：+5pp vs lexical
   - 实测：仅验证排序逻辑正确，**未量化质量提升**
   - 原因：需完整评测集（pilot.jsonl）和 baseline 对比

---

## 下一步

方案 A 核心功能已验证，建议：

**选项 1**：继续执行 B（Facts 表评测，预计 3-4 小时）  
**选项 2**：先在目标硬件（11 代 i5）上复测延迟  
**选项 3**：运行完整 complex-pdf 评测，量化质量提升

**当前推荐**：继续执行 B，两者并行验证后再做整体评估。
