"""Build the 101-question pilot answer key (draft, for review).

Run from the repo root:
    python scripts/table_bench_pilot_answers.py
Writes data/multimodal_table_recognition/answers.pilot.jsonl
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DS = ROOT / "data" / "multimodal_table_recognition"


def num(value, unit=None, period=None, raw=None):
    return {"value": value, "unit": unit, "period": period, "raw": raw}


def text(value):
    return {"value": value}


def arr(items, unit=None, order="question"):
    return {"items": items, "unit": unit, "order": order}


def struct(header_rows, rows):
    return {"header_rows": header_rows, "rows": rows}


A: dict[int, dict] = {}


def add(qid, answer, *, page=None, row=None, col=None, cell=None,
        answerable=True, confidence="high", notes=""):
    A[qid] = {
        "answer": answer,
        "answerable": answerable,
        "confidence": confidence,
        "notes": notes,
        "evidence": {"page": page, "row": row, "col": col, "cell": cell},
    }


# ------------------------------------------------------------------ 001.pdf
add(1, struct(
    [["公司名称", "工具名称", "国别", "功能"]],
    [["OpenAI", "AgentKit", "美国"],
     ["OpenAI", "Agent SDK", "美国"],
     ["OpenAI", "Responses API", "美国"],
     ["CrewAI", "CrewAI", "美国"],
     ["LangChain", "LangChain", "美国"],
     ["微软", "AutoGen", "美国"],
     ["字节跳动", "扣子", "中国"],
     ["百度", "AgentBuilder", "中国"],
     ["腾讯", "元器智能体平台", "中国"],
     ["华为", "Versatile-AI", "中国"]]),
    page=1, notes="前3列=公司名称/工具名称/国别")
add(2, text("全场景低代码开发平台，支持拖拽式工作流设计。"),
    page=1, row="字节跳动/扣子", col="功能")
add(3, num(6, unit="个"), page=1, row="国别=美国")
add(4, num(3, unit="个"), page=1, row="公司名称=OpenAI")

# ------------------------------------------------------------------ 006.pdf
add(25, struct(
    [["账龄", "期末余额", "期初余额"]],
    [["1年以内"], ["1-2年"], ["2-3年"], ["3-4年"], ["4-5年"],
     ["5年以上"], ["小计"], ["减：坏账准备"], ["合计"]]),
    page=1, row="按账龄披露应收账款", notes="前1列=账龄")
add(26, arr([160112139.83, 180032578.58], unit="元"), page=1, row="1年以内")
add(27, arr([13470966.56, 17184279.22], unit="元"), page=1, row="5年以上")
add(28, num(-19920438.75, unit="元"), page=1, row="1年以内",
    notes="期末-期初")
add(29, num(-3713312.66, unit="元"), page=1, row="5年以上",
    notes="期末-期初")
add(30, num(1882715.86, unit="元"), page=1, row="1-2年",
    confidence="medium", notes="题干“2年以内”按 1-2 年这一档计；若按累计口径则不同")
add(31, num(-61840.95, unit="元"), page=1, row="2-3年",
    confidence="medium", notes="题干“3年以内”按 2-3 年这一档计；若按累计口径则不同")
add(32, struct(
    [["类别", "期末余额", "", "", "", ""],
     ["", "账面余额", "", "坏账准备", "", "账面价值"]],
    [["单项计提坏账准备的应收账款"], ["按组合计提坏账准备的应收账款"],
     ["其中：信用风险特征组合"], ["合计"]]),
    page=1, row="按坏账准备计提方法分类披露", notes="前2行为多级表头")
add(33, arr([7586126.44, 59.03], unit="元/%"), page=1, row="单项计提/期末")
add(34, num(32239502.30, unit="元"), page=1, row="合计/期末/坏账准备")
add(35, arr([7586126.44, 24653375.86], unit="元"), page=1, row="期末/坏账准备")
add(36, arr([4881245.42, 100.00], unit="元/%"), page=1, row="单项计提/期初")
add(37, num(30650191.70, unit="元"), page=2, row="合计/期初/坏账准备")
add(38, arr([4881245.42, 25768946.28], unit="元"), page=1, row="期初/坏账准备")
add(39, num(2704881.02, unit="元"), page=1, row="单项计提", notes="7,586,126.44-4,881,245.42")
add(40, num(2704881.02, unit="元"), page=1, row="单项计提", notes="与 id 39 重复题干")
add(41, num(-27003325.59, unit="元"), page=1, row="按组合计提", notes="187,427,014.64-214,430,340.23")
add(42, arr(["单项计提坏账准备的应收账款", "按组合计提坏账准备的应收账款"]),
    page=1, notes="不含“其中：信用风险特征组合”子项")
add(43, struct(
    [["单位名称", "期末余额", "", "", ""],
     ["", "账面余额", "坏账准备", "计提比例（%）", "计提理由"]],
    [["新疆蓝海新能源有限公司"], ["新疆海联三邦投资有限公司"],
     ["昌吉市御足堂康体有限公司"], ["昌吉市金海快捷宾馆"], ["合计"]]),
    page=2, row="单项计提坏账准备的应收账款")
add(44, arr(["新疆蓝海新能源有限公司", "新疆海联三邦投资有限公司",
             "昌吉市御足堂康体有限公司", "昌吉市金海快捷宾馆"]), page=2)
add(45, num(1987509.80, unit="元"), page=2, row="新疆海联三邦投资有限公司")
add(46, num(7586126.44, unit="元"), page=2, row="合计/坏账准备")
add(47, text("新疆蓝海新能源有限公司"), page=2, row="坏账准备最高",
    notes="5,264,881.02")
add(48, num(57.94, unit="%"), page=2, notes="(5,264,881.02+1,987,509.80)/(10,529,762.03+1,987,509.80)")
add(49, num(2321245.42, unit="元"), page=2, notes="100% 计提的三家合计")
add(50, arr(["新疆海联三邦投资有限公司", "昌吉市御足堂康体有限公司",
             "昌吉市金海快捷宾馆"]), page=2, notes="按计提理由“预计无法收回”")

# ------------------------------------------------------------------ 007.pdf
add(51, struct(
    [["项目", "房屋及建筑物", "管网设备", "机器设备", "运输工具",
      "办公电子及其他设备", "合计"]],
    [["一、账面原值"], ["1. 期初余额"], ["2. 本期增加金额"], ["购置"],
     ["在建工程转入"], ["其他"], ["3. 本期减少金额"], ["处置或报废"], ["其他"],
     ["4. 期末余额"], ["二、累计折旧"], ["1. 期初余额"], ["2. 本期增加金额"],
     ["本期计提"], ["3. 本期减少金额"], ["处置或报废"], ["4. 期末余额"],
     ["三、减值准备"], ["1. 期初余额"], ["2. 本期增加金额"], ["重分类"],
     ["本期计提"], ["3. 本期减少金额"], ["处置或报废"], ["4. 期末余额"],
     ["四、账面价值"], ["1. 期末账面价值"], ["2. 期初账面价值"]]),
    page=2, row="固定资产情况表")
add(52, num(79954740.25, unit="元"), page=2, notes="908,086,512.30-828,131,772.05")
add(53, num(386382973.78, unit="元"), page=2, notes="161,545,571.17+224,837,402.61")
add(54, text("管网设备"), page=2, notes="429,265,075.91")
add(55, num(120704863.24, unit="元"), page=2, row="累计折旧/本期计提/合计")
add(56, num(5, unit="个"), page=2)
add(57, arr([311640136.81, 1502429632.12, 802815549.18, 33551089.51, 24711347.91],
            unit="元"), page=2, row="账面原值/期末余额")
add(58, arr([0, 0, 81371.67, 1876349.13, 1767848.19], unit="元"),
    page=2, row="账面原值/购置", notes="空白单元格按 0 计")
add(59, arr([0, 0, 1876349.13], unit="元"), page=2, row="账面原值/购置",
    notes="房屋及建筑物、管网设备空白按 0 计")

# ------------------------------------------------------------------ 008.pdf
add(60, arr(["新疆东方环宇投资（集团）有限公司", "昌吉环宇世纪城房地产开发有限公司",
             "昌吉市德声房地产经纪有限公司"]), page=1, row="关联租赁情况")
add(61, arr(["房屋"]), page=1, row="租赁资产种类")
add(62, num(92197.53, unit="元"), page=1, row="合计/承担的租赁负债利息支出/本期")
add(63, arr([5130725.03, 6087088.05], unit="元"), page=1, row="关键管理人员薪酬")
add(64, num(956363.02, unit="元"), page=1, notes="6,087,088.05-5,130,725.03")
add(65, num(3, unit="个"), page=1)
add(66, text("昌吉市德声房地产经纪有限公司"), page=1, notes="864,930.64")
add(67, num(140330.21, unit="元"), page=1, row="应收账款/昌吉高新明德")
add(68, num(28066.04, unit="元"), page=1, row="应收账款/昌吉高新明德")
add(69, num(2, unit="类"), page=1, notes="应收账款、其他应收款")
add(70, num(105000.00, unit="元"), page=1, notes="100,000.00+5,000.00")

# ------------------------------------------------------------------ 002.pdf
add(5, arr([188661393.95, None, None, 46023324.74], unit="元"), page=1,
    confidence="medium", notes="应收票据、应收款项融资在表中为空")
add(6, num(18945194.71, unit="元", period="期末"), page=1, row="长期股权投资")
add(7, arr([95250987.68, 881323.23, 15401527.35, 10540766.93], unit="元"),
    page=2, row="非流动负债", notes="长期借款/租赁负债/递延收益/递延所得税负债")
add(8, arr([17663778.06, 24132677.69, 908086512.30, 26653628.18, 3907669.91,
            105814633.66, 135604327.01, 3531360.81, 25088416.69, 161613200.00],
            unit="元"), page=1, row="非流动资产/上期末",
    notes="长期股权投资/投资性房地产/固定资产/在建工程/使用权资产/无形资产/商誉/长期待摊费用/递延所得税资产/其他非流动资产")
add(9, arr([2794275324.10, 2918275906.82], unit="元"), page=1, row="资产总计")
add(10, num(13, unit="项"), page=1, confidence="medium",
    notes="不含“流动资产合计”；含空行")
add(11, num(18, unit="项"), page=1, confidence="medium",
    notes="不含“非流动资产合计”；含空行")
add(12, num(13, unit="项"), page=2, confidence="medium",
    notes="不含“流动负债合计”；含空行")
add(13, num(200037797.59, unit="元"), page=1,
    notes="168,038,519.79+31,999,277.80；应收票据/应收款项融资为 0")
add(14, arr(["优先股", "永续债"]), page=2, row="应付债券",
    confidence="medium", notes="应付债券本期无金额，仅列示其中项")
add(15, arr([135088205.15], unit="元"), page=2,
    notes="股东权益合计-归属于母公司股东权益合计=少数股东权益")

# ------------------------------------------------------------------ 011.jpg
add(99, text("Course Outline"), page=1)
add(100, text("中英混合"), page=1)
add(101, num(2, unit="列"), page=1, confidence="medium",
    notes="主表为“标签-值”两列；首行拆成 4 个单元格")
add(102, text("课程代码（Course Code）"), page=1)
add(103, text("学分（Credits）"), page=1)
add(104, text("trial"), page=1)
add(105, num(3, unit="学分"), page=1)
add(106, text("生物信息学算法原理 / Algorithms in computational biology"), page=1)
add(107, text("培养计划课程"), page=1)
add(108, arr(["双语/全英文（Chinese or English）",
              "生命科学技术学院 School of Life Sciences and Biotechnology",
              "概率统计 Probability and Statistics", "韦朝春"]), page=1)

# ------------------------------------------------------------------ 020.png
add(189, text("Program 1.1: Food regulatory activity and services to the Minister and Parliament"),
    page=1)
add(190, text("英文"), page=1)
add(191, num(6, unit="列"), page=1, confidence="medium",
    notes="项目列+5 个年度列；若只数年度列则为 5")
add(192, text("项目名称（最左列无显式表头）"), page=1, confidence="medium")
add(193, text("2015-16 Forward year 3"), page=1)
add(194, num(22429, unit="$'000"), page=1, row="Total for Program 1.1/2011-12")
add(195, num(21572, unit="$'000"), page=1, row="Total expenses for Outcome 1/2012-13")
add(196, num(0, unit="$'000"), page=1, row="Operating deficit (surplus)/2013-14",
    notes="表中为“-”")
add(197, {"value": None}, page=1, answerable=False,
    notes="可见表中没有“Expenses from own-source income”行，无法作答")
add(198, arr([129, 129, "$'000", 5]), page=1,
    notes="Average staffing level 两列、单位、年度列数")

# ------------------------------------------------------------------ 028.jpg
add(269, text("20__-20__ 学期第__学期课程表"), page=1, confidence="medium",
    notes="原图标题中的年份/学期为空白")
add(270, text("中文"), page=1)
add(271, num(6, unit="列"), page=1, notes="时间+星期一至星期五")
add(272, text("时间"), page=1)
add(273, text("星期五"), page=1)
add(274, text("计算机网络工程"), page=1)
add(275, text("计算机网络技术"), page=1)
add(276, text("XX网络1班"), page=1)
add(277, text("windows网络服务搭建配置与管理（1-15周）"), page=1,
    row="星期一/第一二节")
add(278, arr(["大学生心理健康教育（1-4周）", "网络设备及应用（1-16周）", None, 5]),
    page=1, confidence="medium", notes="表中没有“午休”行，故为 null")

# ------------------------------------------------------------------ 084.png
add(809, struct(
    [["Chemical name", "International number", "Vendor", "Resistance index",
      "Density", "Viscosity", "Freezing point", "Packaging", "Pack size",
      "Unit", "Price", "Last update"]], []),
    page=1, notes="不含最左侧复选框列")
add(810, text("Formosa"), page=1, row="Ferric Nitrate/Vendor")
add(811, num(4535.26, unit="g/m³"), page=1, row="n-Pentane/Density")
add(812, num(250.00, unit="kg"), page=1, row="Glycol Ether PM/Pack size")
add(813, text("LG Chem."), page=1, row="Zinc Oxide USP/Vendor")
add(814, num(54.21, unit="m²/s"), page=1, row="Ortho-Dichlorobenzene/Viscosity")
add(815, text("April 25, 2017"), page=1, row="Phosphoric Acid 85%/Last update")
add(816, num(4899.30, unit="g/m³"), page=1, notes="364.04+4535.26")
add(817, text("Stearalkonium Chloride、Guar Gum（并列 0.9658）"), page=1,
    confidence="medium", notes="两者 Resistance index 均为 0.9658")
add(818, num(205.00, unit="L"), page=1, notes="105.00+100.00")


def main() -> None:
    questions = [
        json.loads(line)
        for line in (DS / "questions.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    by_id = {q["id"]: q for q in questions}
    missing = sorted(set(A) - set(by_id))
    if missing:
        raise SystemExit(f"unknown ids: {missing}")

    records = []
    for qid in sorted(A):
        q = by_id[qid]
        item = A[qid]
        records.append({
            "id": qid,
            "file": q["file"],
            "source_type": q["source_type"],
            "question_type": q["question_type"],
            "question": q["question"],
            "answer_format": q["answer_format"],
            "answer": item["answer"],
            "answerable": item["answerable"],
            "confidence": item["confidence"],
            "annotator": "agent:draft",
            "evidence": item["evidence"],
            "notes": item["notes"],
        })
    out = DS / "answers.pilot.jsonl"
    out.write_text(
        "\n".join(json.dumps(record, ensure_ascii=False) for record in records),
        encoding="utf-8",
    )
    print(f"wrote {len(records)} answers -> {out}")
    print("unanswerable:", [r["id"] for r in records if not r["answerable"]])
    print("medium confidence:", [r["id"] for r in records if r["confidence"] != "high"])


if __name__ == "__main__":
    main()
