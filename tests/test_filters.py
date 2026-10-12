from __future__ import annotations

import pytest

from knowmcp.filters import FilterParseError, merge_filters, parse_filter_expr
from knowmcp.models import ContentType, SearchFilter


def test_parse_content_type_and_metadata():
    parsed = parse_filter_expr("type=code AND lang=python")
    assert parsed.content_types == [ContentType.CODE]
    assert parsed.metadata == {"lang": "python"}


def test_parse_any_of_content_types():
    parsed = parse_filter_expr("type=markdown,code")
    assert parsed.content_types == [ContentType.MARKDOWN, ContentType.CODE]


def test_parse_path_operators():
    parsed = parse_filter_expr("path^=docs/ AND path~**/*.py")
    assert parsed.path_prefix == "docs/"
    assert parsed.path_glob == "**/*.py"


def test_parse_source_negation():
    parsed = parse_filter_expr('source!=build.log AND source="a/b.md"')
    assert parsed.exclude_sources == ["build.log"]
    assert parsed.sources == ["a/b.md"]


def test_parse_meta_key():
    parsed = parse_filter_expr("meta.symbol=main")
    assert parsed.metadata == {"symbol": "main"}


def test_parse_invalid_term():
    with pytest.raises(FilterParseError):
        parse_filter_expr("nonsense")
    with pytest.raises(FilterParseError):
        parse_filter_expr("type=unknown")
    with pytest.raises(FilterParseError):
        parse_filter_expr("path=foo")


def test_merge_filters():
    merged = merge_filters(
        SearchFilter(content_types=[ContentType.CODE], path_prefix="src"),
        parse_filter_expr("lang=go AND path~**/*.go"),
    )
    assert merged.content_types == [ContentType.CODE]
    assert merged.metadata == {"lang": "go"}
    assert merged.path_prefix == "src"
    assert merged.path_glob == "**/*.go"


def test_empty_and_client_side_flags():
    assert SearchFilter().is_empty()
    assert SearchFilter(path_glob="**/*.py").has_client_side
    assert not SearchFilter(content_types=[ContentType.CODE]).has_client_side
