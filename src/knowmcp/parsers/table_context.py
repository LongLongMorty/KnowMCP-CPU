"""Table-level context (unit / currency / footnotes) for chunk headers.

Financial tables usually state their unit once, above or below the grid, and a
footnote at the bottom.  After 480/166 chunking those lines land in one chunk
only, so later chunks lose the scale.  This module extracts the context from a
page's text and renders a short header that the splitter repeats on every chunk
derived from that block.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_UNIT_PATTERNS = (
    re.compile(r"金额单位均为\s*([^\s，,。;；）)]+)"),
    re.compile(r"单位[:：]\s*([^\s，,。;；|）)]+)"),
)
_UNIT_TOKENS = re.compile(
    r"^(?:人民币)?(?:元|万元|亿元|千元|百万元|美元|千美元|万美元|港元|欧元|"
    r"in\s+thousands?)$",
    re.IGNORECASE,
)
_IN_THOUSANDS = re.compile(r"in\s+thousands?", re.IGNORECASE)
_FOOTNOTE = re.compile(
    # "注1：..." / "注：" are footnotes; "注释3．" is a section heading.
    r"^(?:注(?!释)\s*\d*\s*[:：]|\*+|see\s+accompanying\s+notes)",
    re.IGNORECASE,
)
_CURRENCIES = (
    ("人民币", "CNY"),
    ("美元", "USD"),
    ("港元", "HKD"),
    ("欧元", "EUR"),
    ("CNY", "CNY"),
    ("USD", "USD"),
    ("HKD", "HKD"),
    ("EUR", "EUR"),
)
MAX_HEADER = 240


@dataclass(slots=True)
class TableContext:
    title: str | None = None
    unit: str | None = None
    currency: str | None = None
    footnotes: list[str] = field(default_factory=list)
    column_units: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "unit": self.unit,
            "currency": self.currency,
            "footnotes": list(self.footnotes),
            "column_units": list(self.column_units),
        }


# Column-level units seen in UI/research tables.  The header keyword keeps a
# stray "$" in prose from being mistaken for a Price column.
_COLUMN_UNITS = (
    ("Density", "density", re.compile(r"g\s*/\s*m\s*(?:3|³)", re.IGNORECASE), "g/m³"),
    ("Viscosity", "viscosity", re.compile(r"m\s*(?:2|²)\s*/\s*s", re.IGNORECASE), "m²/s"),
    ("Freezing point", "freezing", re.compile(r"°\s*C|℃", re.IGNORECASE), "°C"),
    ("Price", "price", re.compile(r"\$"), "$"),
)


def extract_table_context(text: str) -> TableContext | None:
    """Pull unit / currency / footnotes out of a page's text, or ``None``.

    Deliberately conservative: a bare "元" in prose is not a unit; the unit must
    follow "单位：" / "金额单位均为" or be the English "In Thousands" phrase.
    """
    if not text or not text.strip():
        return None

    unit: str | None = None
    for pattern in _UNIT_PATTERNS:
        match = pattern.search(text)
        if match:
            candidate = match.group(1).strip("：: ")
            if _UNIT_TOKENS.match(candidate):
                unit = candidate
                break
    if unit is None and _IN_THOUSANDS.search(text):
        unit = "In Thousands"

    currency: str | None = None
    haystack = f"{unit or ''} {text[:2000]}"
    for token, code in _CURRENCIES:
        if token.casefold() in haystack.casefold():
            currency = code
            break
    if currency is None and unit and "thousand" in unit.casefold() and "$" in text:
        currency = "USD"

    footnotes: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if len(stripped) < 6 or len(stripped) > 240:
            continue
        if _FOOTNOTE.match(stripped):
            footnotes.append(stripped)
            if len(footnotes) >= 3:
                break

    lowered = text.casefold()
    column_units = [
        {"column": column, "unit": unit_value}
        for column, keyword, unit_pattern, unit_value in _COLUMN_UNITS
        if keyword in lowered and unit_pattern.search(text)
    ]

    if not unit and not currency and not footnotes and not column_units:
        return None
    return TableContext(
        unit=unit,
        currency=currency,
        footnotes=footnotes,
        column_units=column_units,
    )


_COMPANY = re.compile(
    r"([\u4e00-\u9fff（）()]{4,40}?(?:股份有限公司|有限责任公司|有限公司|集团|公司))"
)
_YEAR = re.compile(r"(20\d{2})")
_TABLE_HINTS = ("项目", "期末余额", "期初余额", "合计", "金额", "Table", "Total", "Amount")
_TABLE_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d{2}")


def document_key(text: str) -> str | None:
    """Company + report year, used to carry a statement's unit to its notes.

    Returns ``None`` when either part is missing, so unrelated documents never
    inherit each other's context.
    """
    company = _COMPANY.search(text or "")
    year = _YEAR.search(text or "")
    if not company or not year:
        return None
    # OCR often prefixes the name with "编制单位：" / "公司名称：".
    name = re.sub(r"^(?:编制单位|公司名称|单位名称|单位)\s*[:：]?\s*", "", company.group(1))
    return f"{name}|{year.group(1)}"


def looks_like_table(text: str) -> bool:
    """Cheap gate before attaching an inherited unit to a narrative page."""
    if len(_TABLE_NUMBER.findall(text or "")) >= 3:
        return True
    lowered = (text or "").casefold()
    return sum(hint.casefold() in lowered for hint in _TABLE_HINTS) >= 2


_TIME_RANGE = re.compile(
    r"(\d{1,2})[:：](\d{2})\s*[-–—－~至]\s*(\d{1,2})[:：](\d{2})"
)
_TIME = re.compile(r"(\d{1,2})[:：](\d{2})")


def _minutes(hour: str, minute: str) -> int:
    return int(hour) * 60 + int(minute)


def annotate_durations(text: str, *, pair_times: bool = False) -> str:
    """Append ``（N 分钟）`` to a time range so the row keeps its unit.

    ``pair_times`` is for a table cell that contains a start and an end time on
    separate lines (010's time column): ``9:30\\n12:00`` becomes
    ``9:30\\n12:00（150 分钟）``.  Do not enable it for a whole page, where the
    first two times may belong to different rows.
    """
    if not text or "分钟" in text or "小时" in text:
        return text

    def replace(match: re.Match) -> str:
        minutes = _minutes(match.group(3), match.group(4)) - _minutes(
            match.group(1), match.group(2)
        )
        return f"{match.group(0)}（{minutes} 分钟）" if minutes > 0 else match.group(0)

    result = _TIME_RANGE.sub(replace, text)
    if result != text:
        return result
    if pair_times:
        times = _TIME.findall(result)
        if len(times) == 2:
            minutes = _minutes(*times[1]) - _minutes(*times[0])
            if minutes > 0:
                return f"{result}（{minutes} 分钟）"
    return result


def render_context_header(context: TableContext | dict | None) -> str:
    """Render ``[表：... | 单位：... | 币种：... | 注：...]`` (bounded length)."""
    if context is None:
        return ""
    if isinstance(context, dict):
        title = context.get("title")
        unit = context.get("unit")
        currency = context.get("currency")
        footnotes = context.get("footnotes") or []
        column_units = context.get("column_units") or []
    else:
        title, unit, currency, footnotes, column_units = (
            context.title,
            context.unit,
            context.currency,
            context.footnotes,
            context.column_units,
        )

    parts: list[str] = []
    if title:
        parts.append(f"表：{title}")
    if unit:
        parts.append(f"单位：{unit}")
    if currency:
        parts.append(f"币种：{currency}")
    if column_units:
        parts.append("列单位：" + "；".join(
            f"{column['column']}={column['unit']}" for column in column_units
        ))
    if footnotes:
        parts.append("注：" + "；".join(str(note) for note in footnotes))
    if not parts:
        return ""
    header = "[" + " | ".join(parts) + "]"
    if len(header) > MAX_HEADER:
        header = header[: MAX_HEADER - 1] + "]"
    return header
