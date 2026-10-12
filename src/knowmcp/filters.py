from __future__ import annotations

import re

from .models import ContentType, SearchFilter


class FilterParseError(ValueError):
    """Raised when a filter expression cannot be parsed."""


_AND_SPLIT = re.compile(r"\s+(?:AND|&&)\s+", re.IGNORECASE)
_TERM = re.compile(r"^([A-Za-z_][\w.]*)\s*(!=|~|\^=|=)\s*(.+)$")
_METADATA_FIELDS = {"lang", "kind", "symbol", "heading", "title", "enclosing", "page", "part"}


def parse_filter_expr(expr: str | None) -> SearchFilter:
    """Parse a compact AND-expression into a SearchFilter.

    Grammar (case-insensitive)::

        expr  := term (AND term)*
        term  := field op value
        field := type | source | path | lang | kind | heading | meta.<key>
        op    := "=" | "!=" | "~" | "^="

    Examples::

        type=code AND lang=python
        type=markdown,code AND path^=docs/
        source!=build.log AND path~src/**/*.py
    """
    if not expr or not expr.strip():
        return SearchFilter()
    result = SearchFilter()
    for raw_term in _AND_SPLIT.split(expr.strip()):
        term = raw_term.strip()
        if term:
            _apply_term(result, term)
    return result


def merge_filters(*filters: SearchFilter | None) -> SearchFilter:
    merged = SearchFilter()
    for current in filters:
        if current is None:
            continue
        if current.content_types:
            merged.content_types = _dedupe(
                (merged.content_types or []) + list(current.content_types)
            )
        if current.sources:
            merged.sources = _dedupe((merged.sources or []) + list(current.sources))
        if current.exclude_sources:
            merged.exclude_sources = _dedupe(
                (merged.exclude_sources or []) + list(current.exclude_sources)
            )
        if current.metadata:
            merged.metadata = {**(merged.metadata or {}), **current.metadata}
        if current.metadata_exclude:
            merged.metadata_exclude = {
                **(merged.metadata_exclude or {}),
                **current.metadata_exclude,
            }
        if current.path_prefix:
            merged.path_prefix = current.path_prefix
        if current.path_glob:
            merged.path_glob = current.path_glob
        if current.exclude_path_glob:
            merged.exclude_path_glob = current.exclude_path_glob
    return merged


def _apply_term(target: SearchFilter, term: str) -> None:
    match = _TERM.match(term)
    if not match:
        raise FilterParseError(f"invalid filter term: {term!r}")
    field = match.group(1).lower()
    operator = match.group(2)
    raw_value = _unquote(match.group(3).strip())
    values = [v.strip() for v in raw_value.split(",") if v.strip()]

    if field in {"type", "content_type"}:
        _require(operator == "=", "content type only supports '='")
        target.content_types = _dedupe(
            (target.content_types or []) + [_to_content_type(v) for v in values]
        )
    elif field == "source":
        if operator == "=":
            target.sources = _dedupe((target.sources or []) + values)
        elif operator == "!=":
            target.exclude_sources = _dedupe((target.exclude_sources or []) + values)
        else:
            raise FilterParseError("source supports '=' or '!='")
    elif field == "path":
        if operator == "^=":
            target.path_prefix = raw_value
        elif operator == "~":
            target.path_glob = raw_value
        elif operator == "!=":
            target.exclude_path_glob = raw_value
        else:
            raise FilterParseError("path supports '^=', '~' or '!='")
    elif field in _METADATA_FIELDS or field.startswith("meta."):
        key = field[5:] if field.startswith("meta.") else field
        if not key:
            raise FilterParseError("meta.<key> requires a key")
        if operator == "=":
            target.metadata = {**(target.metadata or {}), key: raw_value}
        elif operator == "!=":
            target.metadata_exclude = {
                **(target.metadata_exclude or {}),
                key: raw_value,
            }
        else:
            raise FilterParseError(f"{field} supports '=' or '!='")
    else:
        raise FilterParseError(f"unknown filter field: {field!r}")


def _to_content_type(value: str) -> ContentType:
    try:
        return ContentType(value.lower())
    except ValueError as exc:
        valid = ", ".join(item.value for item in ContentType)
        raise FilterParseError(f"unknown content type {value!r}; valid: {valid}") from exc


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise FilterParseError(message)


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    return value


def _dedupe(values: list) -> list:
    return list(dict.fromkeys(values))
