"""Document precedence cues extraction from full-text content.

Extracts temporal, hierarchical, and textual clues from documents that help
resolve conflicts when multiple sources disagree on the same fact.

The extractor does NOT make precedence decisions — it only extracts cues. The
agent applies resolution rules based on these cues and discloses the reasoning.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from ..parsers.base import TextBlock


@dataclass
class PrecedenceCues:
    """Document precedence cues extracted from full-text content.

    All cues are self-described by the document; they do not prove authenticity
    (e.g., a fake "official file" would still extract its self-claimed cues).
    """
    doc_type_keywords: list[str] = field(default_factory=list)
    # e.g. ["正式规章制度", "红头文件", "补充协议"]
    date_field_name: str | None = None  # e.g. "生效日期"
    date_field_value: str | None = None  # "YYYY-MM-DD"
    doc_nature: str | None = None  # self-described nature field (truncated)
    deprecates: list[str] = field(default_factory=list)  # deprecated doc IDs/names
    priority_clause: str | None = None  # "以本协议为准..." (truncated to 200 chars)
    disclaimer_clause: str | None = None  # "仅供参考..." (truncated to 200 chars)
    time_window: tuple[str, str] | None = None  # (start, end) ISO datetime strings
    scope_keywords: list[str] = field(default_factory=list)  # e.g. ["技术部", "驻场"]
    # Finance, non-hierarchical: audit / restatement status phrases found in
    # the text, in _AUDIT_CUES order (e.g. ["未经审计"], ["会计差错更正"]).
    # Several may co-occur (an annual report can mention both); the agent
    # weighs them, the extractor does not pick one.
    audit_cues: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    def is_empty(self) -> bool:
        return not any(asdict(self).values())


def _strip_markdown(text: str) -> str:
    """Remove Markdown bold/italic markers and headers to match plain text."""
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)  # **bold**
    text = re.sub(r"\*([^*]+)\*", r"\1", text)  # *italic*
    text = re.sub(r"^#+\s+", "", text, flags=re.MULTILINE)  # # headers
    return text


# Date field names in priority order
_DATE_FIELDS = [
    "生效日期", "签订日期", "签发日期", "发布日期", "披露日期",
    "编制日期", "创建日期", "最后编辑", "最后同步",
]

# Type keywords to extract
_TYPE_KEYWORDS = [
    "正式规章", "红头文件", "补充协议", "主合同", "劳动合同", "司法解释",
    "官方年报", "审计报告", "券商研报", "媒体榜单", "应急预案", "技术规范",
    "员工手册", "FAQ", "飞书", "Wiki", "备忘", "聊天记录", "非正式",
    # Finance: statutory disclosure vs marketing material, report kinds.
    "基金合同", "招募说明书", "产品资料概要", "托管协议",
    "宣传推介材料", "推介材料", "产品一页纸", "路演材料",
    "业绩快报", "业绩预告", "年度报告", "半年度报告", "季度报告", "更正公告",
]

# Audit / restatement status. Restatement phrases come first: a correction
# notice published later can overturn figures in an earlier audited report.
RESTATEMENT_CUES = ("会计差错更正", "前期差错更正", "追溯重述", "更正公告", "更正后")
_AUDIT_CUES = (*RESTATEMENT_CUES, "未经审计", "标准无保留意见", "经审计")

# Accounting scope is per chunk, not per document: one annual report holds
# both the consolidated and the parent-company statements.
_STATEMENTS = r"(?:资产负债表|利润表|现金流量表|所有者权益变动表|股东权益变动表|财务报表|报表|口径)"
_SCOPE_PATTERNS = (
    ("合并", re.compile(rf"合并{_STATEMENTS}")),
    ("母公司", re.compile(rf"母公司{_STATEMENTS}")),
    ("扣非", re.compile(r"扣除非经常性损益|扣非")),
)


def accounting_scope(text: str) -> list[str]:
    """Accounting scope labels named in one chunk: 合并 / 母公司 / 扣非.

    Only statement-level phrases count ("合并利润表", "母公司口径"), so
    "合并范围" or "企业合并" do not tag a chunk as consolidated.
    """
    return [label for label, pattern in _SCOPE_PATTERNS if pattern.search(text)]


def extract_precedence_cues(blocks: list[TextBlock]) -> PrecedenceCues:
    """Extract precedence cues from document text blocks.

    Returns a PrecedenceCues object with all fields populated based on patterns
    found in the full-text content. Missing cues result in None/empty fields.
    """
    full_text = "\n".join(block.text for block in blocks)
    stripped = _strip_markdown(full_text)
    cues = PrecedenceCues()

    # Extract date field (take first match in priority order)
    for field_name in _DATE_FIELDS:
        pattern = rf"{field_name}\s*[：:]\s*(\d{{4}})\s*[-年]\s*(\d{{1,2}})\s*[-月]\s*(\d{{1,2}})"
        match = re.search(pattern, stripped)
        if match:
            y, m, d = match.groups()
            cues.date_field_name = field_name
            cues.date_field_value = f"{y}-{m.zfill(2)}-{d.zfill(2)}"
            break

    # Extract doc type keywords
    for kw in _TYPE_KEYWORDS:
        if kw in stripped:
            cues.doc_type_keywords.append(kw)

    # Extract nature field (first 100 chars of the field value)
    nature_fields = ["文档性质", "法律属性", "指令性质", "协议性质", "文件性质", "来源分类", "文档状态", "效力声明"]
    for field_key in nature_fields:
        pattern = rf"{field_key}\s*[：:]\s*([^\n]{{1,100}})"
        match = re.search(pattern, stripped)
        if match:
            cues.doc_nature = match.group(1).strip()
            break

    # Deprecation: in each sentence that says 废止/作废, collect the document
    # numbers and 《titles》 it names (they may come before or after the verb:
    # "原《…》（XTD-ADM-2023-088）自本办法生效之日起全案废止").
    for sentence in re.split(r"[。\n]", stripped):
        if not re.search(r"废止|作废", sentence):
            continue
        for ref in re.findall(r"《[^》]{3,40}》|[A-Z]{2,}(?:-[A-Z0-9]+){2,}", sentence):
            if ref not in cues.deprecates:
                cues.deprecates.append(ref)

    # Priority clause (first occurrence, truncated to 200 chars)
    priority_patterns = [
        r"以本[^，。]{1,30}为准",
        r"优先于[^，。]{1,30}",
        r"[^，。]{1,30}具有[^，。]{0,20}优先[权执行]",
    ]
    for pat in priority_patterns:
        match = re.search(pat, stripped)
        if match:
            start = max(0, match.start() - 50)
            cues.priority_clause = stripped[start:match.end() + 150][:200]
            break

    # Disclaimer clause
    disclaimer_patterns = [
        r"仅供[^，。]{0,20}参考",
        # Fund marketing material: "不构成投资建议…以基金合同、招募说明书为准"
        r"不构成[^，。]{0,10}建议",
        r"具体以[^，。]{1,30}为准",
        r"请以[^，。]{1,30}为准",
        r"不承担[^，。]{0,20}责任",
        r"本[^，]{1,20}不作为[^，。]{0,30}依据",
    ]
    for pat in disclaimer_patterns:
        match = re.search(pat, stripped)
        if match:
            start = max(0, match.start() - 50)
            cues.disclaimer_clause = stripped[start:match.end() + 150][:200]
            break

    # Time window (strict format: YYYY年MM月DD日 HH:MM(:SS) 至 YYYY年MM月DD日 HH:MM(:SS))
    tw_pattern = (
        r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s+"
        r"(\d{1,2})\s*:\s*(\d{2})(?:\s*:\s*(\d{2}))?\s+"
        r"至\s+"
        r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s+"
        r"(\d{1,2})\s*:\s*(\d{2})(?:\s*:\s*(\d{2}))?"
    )
    match = re.search(tw_pattern, stripped)
    if match:
        y1, m1, d1, h1, min1, s1, y2, m2, d2, h2, min2, s2 = match.groups()
        start = f"{y1}-{m1.zfill(2)}-{d1.zfill(2)}T{h1.zfill(2)}:{min1}:{s1 or '00'}"
        end = f"{y2}-{m2.zfill(2)}-{d2.zfill(2)}T{h2.zfill(2)}:{min2}:{s2 or '00'}"
        cues.time_window = (start, end)

    # Scope keywords (look for "适用范围" or "适用对象" field)
    scope_pattern = r"适用(?:范围|对象)\s*[：:]\s*([^\n]{1,100})"
    match = re.search(scope_pattern, stripped)
    if match:
        scope_text = match.group(1)
        # Extract key phrases (简化版：按逗号分割，去除"的"等语气词)
        for part in re.split(r"[，、；]", scope_text):
            part = part.strip().rstrip("的员工用户订单等")
            if len(part) >= 2:
                cues.scope_keywords.append(part)

    cues.audit_cues = [cue for cue in _AUDIT_CUES if cue in stripped]
    # "未经审计" contains "经审计"; do not also report the latter for it.
    if "未经审计" in cues.audit_cues and "经审计" in cues.audit_cues \
            and stripped.count("经审计") == stripped.count("未经审计"):
        cues.audit_cues.remove("经审计")
    return cues


def has_override_cue(metadata: dict) -> bool:
    """True when a chunk's document claims to override others: an explicit
    priority clause, a deprecation, a time window, or a restatement notice.

    Used by retrieval to keep at least one such chunk in the returned set.
    """
    cues = metadata.get("precedence") or {}
    return bool(
        cues.get("priority_clause") or cues.get("deprecates") or cues.get("time_window")
        or any(cue in RESTATEMENT_CUES for cue in cues.get("audit_cues") or ())
    )


