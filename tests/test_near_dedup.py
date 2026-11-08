from knowmcp.models import ContentType, SearchResult
from knowmcp.services import RetrievalService


def item(identifier, text, *, collection="kb", source=None):
    return SearchResult(id=identifier, score=1.0, text=text, collection=collection,
                        source_path=source or f"{identifier}.md", relative_path=source or f"{identifier}.md",
                        content_type=ContentType.MARKDOWN, chunk_index=0,
                        metadata={"page": 3})


def texts():
    base = "The local knowledge system returns evidence with references. " * 3
    return base + "Final result is verified.", base + "Final result is verified。"


def test_near_duplicate_keeps_best_ranked_source_and_citation():
    one, two = texts()
    first = item("first", one, source="report.docx")
    second = item("second", two, source="report.pdf")
    service = RetrievalService(None, None, near_dedup=True)
    ranked = service._dedup([first, second])
    assert [r.id for r in ranked] == ["first"]
    assert ranked[0].citation["source_path"] == "report.docx"
    assert ranked[0].citation["location"]["page"] == 3
    assert ranked[0].text == one


def test_off_switch_keeps_old_exact_only_behavior():
    one, two = texts()
    service = RetrievalService(None, None, near_dedup=False)
    assert len(service._dedup([item("a", one), item("b", two)])) == 2
    assert len(service._dedup([item("a", one), item("b", one)])) == 1


def test_different_numbers_negation_and_entities_are_not_removed():
    base = "A long description of the system and its requirements. " * 4
    chinese = "该系统提供检索功能和数据管理能力。" * 12
    items = [item("1", base + "Cost is 1.0."), item("2", base + "Cost is 1.1."),
             item("3", base + "The system is safe."), item("4", base + "The system is not safe."),
             item("5", base + "The product is an apple."), item("6", base + "The product is a grape."),
             item("7", chinese + "支持上传。"), item("8", chinese + "不支持上传。")]
    assert len(RetrievalService(None, None, near_dedup=True)._dedup(items)) == len(items)


def test_short_table_cross_collection_and_distinct_adjacent_evidence_are_kept():
    one, two = texts()
    table = "| metric | value | details |\n" + "| recall | 88 | measured |\n" * 5
    rows = [item("a", one), item("b", two, collection="other"),
            item("c", "short text."), item("d", "short text。"),
            item("e", table), item("f", table.replace("measured", "measured。", 1)),
            item("g", one + "新", source="a.md")]
    assert len(RetrievalService(None, None, near_dedup=True)._dedup(rows)) == len(rows)


def test_search_and_search_many_apply_same_dedup_behavior():
    one, two = texts()

    class Embedding:
        supports_sparse = False

        def embed_query(self, query):
            return [1.0]

    class Store:
        def search(self, collection, **kwargs):
            return [item("a", one, collection=collection), item("b", two, collection=collection)]

    service = RetrievalService(Embedding(), Store(), near_dedup=True)
    assert [r.id for r in service.search("kb", "query", limit=5)] == ["a"]
    assert len(service.search_many(["kb", "other"], "query", limit=5)) == 1
