from __future__ import annotations

import numpy as np
import pytest

from knowmcp.embeddings.base import SparseVector
from knowmcp.models import Chunk, ContentType, SearchFilter
from knowmcp.vectorstore import QdrantVectorStore, SearchMode, SqliteVectorStore
from knowmcp.vectorstore.sqlite_store import fts_query

DIM = 16


def _chunk(i, *, source="a.md", rel=None, text=None, file_hash="h1", ct=ContentType.MARKDOWN, meta=None):
    return Chunk(
        id=Chunk.make_id("c", source, file_hash, i),
        text=text or f"chunk number {i}",
        collection="c",
        source_path=source,
        relative_path=rel or source,
        content_type=ct,
        chunk_index=i,
        file_hash=file_hash,
        metadata=meta or {},
    )


def _vec(seed):
    return np.random.default_rng(seed).standard_normal(DIM).tolist()


@pytest.fixture
def store(tmp_path):
    s = SqliteVectorStore(tmp_path / "v.db")
    s.ensure_collection("c", dense_dim=DIM)
    yield s
    s.close()


def _search(store, seed, limit=5, **kw):
    return store.search("c", query_dense=_vec(seed), query_sparse=None, limit=limit, mode=SearchMode.DENSE, **kw)


def test_roundtrip_and_ordering(store):
    chunks = [_chunk(i, meta={"lang": "py", "n": i}) for i in range(10)]
    store.upsert(chunks, [_vec(i) for i in range(10)])
    assert store.count("c") == 10
    top = _search(store, 3, limit=3)
    assert top[0].chunk_index == 3 and top[0].score == pytest.approx(1.0, abs=1e-5)
    assert top[0].metadata == {"lang": "py", "n": 3}
    assert top[0].content_type is ContentType.MARKDOWN
    assert [r.score for r in top] == sorted((r.score for r in top), reverse=True)


def test_ties_are_broken_by_content_not_insertion_order(tmp_path):
    from knowmcp.vectorstore.sqlite_store import _stable_key

    def build(order):
        store = SqliteVectorStore(tmp_path / f"v{order[0]}.db")
        store.ensure_collection("c", dense_dim=DIM)
        chunks = [_chunk(i) for i in order]
        store.upsert(chunks, [_vec(0)] * len(order))  # identical vectors -> exact score ties
        ids = [r.id for r in store.search(
            "c", query_dense=_vec(0), query_sparse=None, limit=5, mode=SearchMode.DENSE
        )]
        store.close()
        return ids

    forward = build(list(range(10)))
    reverse = build(list(reversed(range(10))))
    assert forward == reverse  # rebuild in a different order -> identical top-k
    expected = sorted((c.id for c in (_chunk(i) for i in range(10))), key=_stable_key)[:5]
    assert forward == expected


def test_upsert_same_id_updates_in_place(store):
    store.upsert([_chunk(0, text="old")], [_vec(0)])
    store.upsert([_chunk(0, text="new")], [_vec(1)])
    assert store.count("c") == 1
    assert _search(store, 1, limit=1)[0].text == "new"


def test_stale_and_source_deletes(store):
    store.upsert([_chunk(i, file_hash="old") for i in range(3)], [_vec(i) for i in range(3)])
    store.upsert([_chunk(i, file_hash="new") for i in range(2)], [_vec(10 + i) for i in range(2)])
    store.delete_stale_by_source("c", "a.md", "new")
    assert store.count("c") == 2
    assert {r.chunk_index for r in _search(store, 0, limit=10)} == {0, 1}
    store.delete_by_source("c", "a.md")
    assert store.count("c") == 0 and _search(store, 0) == []


def test_persists_across_reopen(tmp_path):
    first = SqliteVectorStore(tmp_path / "v.db")
    first.ensure_collection("c", dense_dim=DIM)
    first.upsert([_chunk(i) for i in range(5)], [_vec(i) for i in range(5)])
    expected = [r.id for r in _search(first, 2)]
    first.close()
    again = SqliteVectorStore(tmp_path / "v.db")
    assert again.list_collections() == ["c"]
    assert [r.id for r in _search(again, 2)] == expected
    again.close()


def test_dimension_mismatch_is_rejected(store):
    with pytest.raises(ValueError, match="dim"):
        store.ensure_collection("c", dense_dim=DIM * 2)
    store.ensure_collection("c", dense_dim=DIM * 2, recreate=True)
    assert store.count("c") == 0


def test_delete_collection(store):
    store.upsert([_chunk(0)], [_vec(0)])
    store.delete_collection("c")
    assert store.list_collections() == []
    with pytest.raises(ValueError):
        store.count("c")


def test_server_filters(store):
    chunks = [
        _chunk(0, source="a.py", ct=ContentType.CODE, meta={"lang": "python"}),
        _chunk(1, source="b.go", ct=ContentType.CODE, meta={"lang": "go"}),
        _chunk(2, source="c.md", ct=ContentType.MARKDOWN),
    ]
    store.upsert(chunks, [_vec(i) for i in range(3)])
    code = _search(store, 0, limit=10, search_filter=SearchFilter(content_types=[ContentType.CODE]))
    assert {r.source_path for r in code} == {"a.py", "b.go"}
    py = _search(store, 0, limit=10, search_filter=SearchFilter(metadata={"lang": "python"}))
    assert [r.source_path for r in py] == ["a.py"]
    not_go = _search(store, 0, limit=10, search_filter=SearchFilter(metadata_exclude={"lang": "go"}))
    assert {r.source_path for r in not_go} == {"a.py", "c.md"}  # missing field passes
    excl = _search(store, 0, limit=10, search_filter=SearchFilter(exclude_sources=["a.py"]))
    assert "a.py" not in {r.source_path for r in excl}


def test_path_filter_still_fills_limit(store):
    # 300 chunks under docs/, 5 under src/ ranked last: Qdrant's fetch x4 would miss them.
    q = np.asarray(_vec(999))
    near = [(q + 0.01 * np.asarray(_vec(i))).tolist() for i in range(300)]
    far = [(-q).tolist()] * 5
    chunks = [_chunk(i, source=f"docs/{i}.md") for i in range(300)]
    chunks += [_chunk(i, source=f"src/{i}.py") for i in range(300, 305)]
    store.upsert(chunks, near + far)
    hits = _search(store, 999, limit=5, search_filter=SearchFilter(path_prefix="src/"))
    assert len(hits) == 5 and all(h.relative_path.startswith("src/") for h in hits)


def test_fts_query_uses_cjk_bigrams():
    assert fts_query("草鱼产量 SPI") == '"草 鱼" OR "鱼 产" OR "产 量" OR "spi"'
    assert fts_query("鱼") == '"鱼"'
    assert fts_query("  !!  ") is None


def test_keyword_fusion_finds_exact_term(tmp_path):
    s = SqliteVectorStore(tmp_path / "v.db", keyword_search=True)
    s.ensure_collection("c", dense_dim=DIM)
    texts = [f"无关内容 {i}" for i in range(20)] + ["2024 年草鱼产量为 616 万吨"]
    s.upsert([_chunk(i, text=t) for i, t in enumerate(texts)], [_vec(i) for i in range(21)])
    hits = s.search("c", query_dense=_vec(0), query_sparse=None, limit=3,
                    mode=SearchMode.HYBRID, query_text="草鱼产量")
    assert any("草鱼" in h.text for h in hits)
    assert {h.matched_by for h in hits} <= {"dense", "keyword", "hybrid"}
    # Dense mode ignores keywords.
    dense = s.search("c", query_dense=_vec(0), query_sparse=None, limit=3,
                     mode=SearchMode.DENSE, query_text="草鱼产量")
    assert all(h.matched_by == "dense" for h in dense)
    s.close()


def test_sparse_search_and_hybrid_rrf(store):
    sparse = [SparseVector([i, 100], [1.0, 0.1]) for i in range(5)]
    store.upsert([_chunk(i) for i in range(5)], [_vec(i) for i in range(5)], sparse)
    only = store.search("c", query_dense=None, query_sparse=SparseVector([3], [1.0]),
                        limit=2, mode=SearchMode.SPARSE)
    assert only[0].chunk_index == 3 and only[0].matched_by == "sparse"
    both = store.search("c", query_dense=_vec(3), query_sparse=SparseVector([3], [1.0]),
                        limit=2, mode=SearchMode.HYBRID)
    assert both[0].chunk_index == 3 and both[0].matched_by == "hybrid"


def test_compaction_after_many_deletes(store):
    for f in range(30):
        store.upsert([_chunk(i, source=f"f{f}.md") for i in range(50)],
                     [_vec(f * 100 + i) for i in range(50)])
    for f in range(25):
        store.delete_by_source("c", f"f{f}.md")
    assert store.count("c") == 250
    hits = _search(store, 2900 + 7, limit=1)
    assert hits[0].source_path == "f29.md" and hits[0].chunk_index == 7


def test_dense_ranking_matches_qdrant(tmp_path):
    sq = SqliteVectorStore(tmp_path / "v.db")
    qd = QdrantVectorStore(location=":memory:")
    chunks = [_chunk(i, source=f"s{i % 7}.md") for i in range(200)]
    vectors = [_vec(i) for i in range(200)]
    for s in (sq, qd):
        s.ensure_collection("c", dense_dim=DIM)
        s.upsert(chunks, vectors)
    for seed in (1000, 1001, 1002):
        a = [r.id for r in _search(sq, seed, limit=10)]
        b = [r.id for r in _search(qd, seed, limit=10)]
        assert a == b
    sq.close()
    qd.close()


def test_concurrent_search_during_writes(store):
    import threading

    store.upsert([_chunk(i, source="base.md") for i in range(50)], [_vec(i) for i in range(50)])
    errors: list[BaseException] = []
    done = threading.Event()

    def writer():
        try:
            for f in range(40):
                store.upsert([_chunk(i, source=f"w{f}.md") for i in range(10)],
                             [_vec(5000 + f * 10 + i) for i in range(10)])
                if f % 3 == 0:
                    store.delete_by_source("c", f"w{f}.md")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            done.set()

    def reader():
        try:
            while not done.is_set():
                assert len(_search(store, 1, limit=5)) == 5
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer)] + [threading.Thread(target=reader) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not errors
    assert store.count("c") == 50 + 40 * 10 - 14 * 10


def test_warm_loads_all_collections(tmp_path):
    first = SqliteVectorStore(tmp_path / "v.db")
    for name in ("x", "y"):
        first.ensure_collection(name, dense_dim=DIM)
        first.upsert([_chunk(0).model_copy(update={"collection": name})], [_vec(0)])
    first.close()
    again = SqliteVectorStore(tmp_path / "v.db")
    again.warm()
    assert again.health()["loaded_vectors"] == {"x": 1, "y": 1}
    again.close()


def test_store_without_fts5_degrades(tmp_path, monkeypatch):
    from knowmcp.vectorstore import sqlite_store as mod

    monkeypatch.setattr(
        mod,
        "_FTS_SCHEMA",
        "CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING nosuchmodule(tokens)",
    )
    s = mod.SqliteVectorStore(tmp_path / "v.db", keyword_search=True)
    try:
        assert s._fts is False
        assert s._keyword is False  # requested but FTS5 unavailable
        s.ensure_collection("c", dense_dim=DIM)
        s.upsert([_chunk(i) for i in range(5)], [_vec(i) for i in range(5)])
        assert s.count("c") == 5
        assert _search(s, 2, limit=2)[0].chunk_index == 2
        hybrid = s.search(
            "c", query_dense=_vec(2), query_sparse=None, limit=2,
            mode=SearchMode.HYBRID, query_text="chunk",
        )
        assert hybrid and all(r.matched_by == "dense" for r in hybrid)
    finally:
        s.close()


def test_app_warns_when_manifest_has_unmigrated_collections(tmp_path, caplog):
    from knowmcp.app import App
    from knowmcp.config import EmbeddingSettings, OcrSettings, QdrantSettings, Settings

    legacy = tmp_path / "qdrant_data"
    legacy.mkdir()
    settings = Settings(
        _env_file=None, data_dir=tmp_path / "data", qdrant=QdrantSettings(path=str(legacy)),
        embedding=EmbeddingSettings(provider="hashing", hash_dimension=32), ocr=OcrSettings(enabled=False),
    )
    app = App(settings)
    try:
        app.state.record("old", "a.md", "h", chunk_count=1, content_type=ContentType.TEXT, mtime=0, size=1)
        with caplog.at_level("WARNING"):
            app.bootstrap()
        assert "migrate_qdrant_to_sqlite" in caplog.text and "old" in caplog.text
    finally:
        app.close()


def test_facts_written_on_upsert(store):
    table_text = (
        "| 账龄 | 期末余额 |\n"
        "|---|---|\n"
        "| 1年以内 | 160,112,139.83 |\n"
    )
    chunk = _chunk(
        0,
        source="006.pdf",
        text=table_text,
        meta={
            "kind": "table",
            "table_source": "pdf",
            "table_id": "page:2:table:0",
            "page": 2,
            "table_index": 0,
            "table_rows": [0, 1],
        },
    )
    store.upsert([chunk], [_vec(1)])
    conn = store._conn
    count = conn.execute("SELECT COUNT(*) FROM facts WHERE chunk_id = ?", (chunk.id,)).fetchone()[0]
    assert count == 1
    fact = conn.execute(
        "SELECT row_label, col_label, value_text, value_num FROM facts WHERE chunk_id = ?",
        (chunk.id,),
    ).fetchone()
    assert fact[0] == "1年以内"
    assert fact[1] == "期末余额"
    assert fact[2] == "160,112,139.83"
    assert fact[3] == 160112139.83


def test_lookup_facts_returns_quality_and_filters_abstain(store):
    text = "| 项目 | 金额 |\n|---|---|\n| 收入 | 100 |\n"
    review_quality = {
        "status": "review",
        "reasons": ["low_row_density"],
        "confidence": 0.79,
        "source": "image_grid",
    }
    abstain_quality = {
        "status": "abstain",
        "reasons": ["low_confidence"],
        "confidence": 0.1,
        "source": "image_grid",
    }
    chunks = [
        _chunk(0, source="review.pdf", text=text, meta={
            "kind": "table", "table_source": "pdf", "table_id": "page:1:table:0",
            "table_rows": [0, 1], "table_quality": review_quality,
        }),
        _chunk(1, source="abstain.pdf", text=text, meta={
            "kind": "table", "table_source": "pdf", "table_id": "page:1:table:0",
            "table_rows": [0, 1], "table_quality": abstain_quality,
        }),
    ]
    store.upsert(chunks, [_vec(1), _vec(2)])

    default_hits = store.lookup_facts("c", "收入", "金额")
    assert [hit["value"] for hit in default_hits] == [None]
    assert default_hits[0]["suppressed"] is True
    assert default_hits[0]["review_required"] is True
    assert default_hits[0]["table_quality"]["status"] == "review"
    assert default_hits[0]["citation"]["table_quality"]["status"] == "review"

    review_hits = store.lookup_facts("c", "收入", "金额", include_review=True)
    assert [hit["value"] for hit in review_hits] == ["100"]
    assert review_hits[0]["suppressed"] is False

    all_hits = store.lookup_facts("c", "收入", "金额", include_abstain=True)
    assert {hit["table_quality"]["status"] for hit in all_hits} == {"review", "abstain"}
    assert all(hit["suppressed"] for hit in all_hits)


def test_facts_deleted_with_chunk(store):
    table_text = (
        "| Label | Value |\n"
        "|---|---|\n"
        "| A | 123 |\n"
    )
    chunk = _chunk(
        0,
        source="f.pdf",
        text=table_text,
        meta={"kind": "table", "table_source": "pdf",
              "table_id": "page:1:table:0", "table_rows": [0, 1]},
    )
    store.upsert([chunk], [_vec(2)])
    conn = store._conn
    count = conn.execute("SELECT COUNT(*) FROM facts WHERE chunk_id = ?", (chunk.id,)).fetchone()[0]
    assert count == 1

    store.delete_by_source("c", "f.pdf")
    count = conn.execute("SELECT COUNT(*) FROM facts WHERE chunk_id = ?", (chunk.id,)).fetchone()[0]
    assert count == 0


def test_facts_replaced_on_reindex(store):
    old_text = (
        "| Label | Value |\n"
        "|---|---|\n"
        "| Old | 999 |\n"
    )
    new_text = (
        "| Label | Value |\n"
        "|---|---|\n"
        "| New | 777 |\n"
    )
    chunk_v1 = _chunk(0, source="g.pdf", text=old_text,
                      meta={"kind": "table", "table_source": "pdf",
                            "table_id": "page:1:table:0", "table_rows": [0, 1]})
    store.upsert([chunk_v1], [_vec(3)])
    chunk_v2 = _chunk(
        0,
        source="g.pdf",
        text=new_text,
        file_hash="h2",
        meta={"kind": "table", "table_source": "pdf",
              "table_id": "page:1:table:0", "table_rows": [0, 1]},
    )
    store.upsert([chunk_v2], [_vec(3)])
    store.delete_stale_by_source("c", "g.pdf", keep_hash="h2")
    conn = store._conn
    facts = conn.execute("SELECT row_label FROM facts WHERE source_path = ?", ("g.pdf",)).fetchall()
    assert [f[0] for f in facts] == ["New"]
    # Same chunk id upserted again: facts are rewritten, not duplicated.
    store.upsert([chunk_v2], [_vec(3)])
    assert conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM facts_fts").fetchone()[0] == 1
    assert conn.execute("SELECT rowid FROM facts_fts WHERE facts_fts MATCH 'New'").fetchone() is not None
    store.delete_collection("c")
    assert conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM facts_fts").fetchone()[0] == 0


def _table_chunk(i, source, rows, page=1):
    body = "\n".join(f"| {label} | {a} | {b} |" for label, a, b in rows)
    text = f"| 项目 | 期末余额 | 期初余额 |\n|---|---|---|\n{body}"
    return _chunk(i, source=source, text=text,
                  meta={"kind": "table", "table_source": "pdf",
                        "table_id": f"page:{page}:table:0", "page": page,
                        "table_index": 0, "table_rows": [0, len(rows)]})


def test_lookup_facts_short_and_long_terms(store):
    store.upsert([
        _table_chunk(0, "a.pdf", [("减：坏账准备", "32,239,502.30", "30,650,191.70"),
                                  ("应收账款", "100", "90")]),
        _table_chunk(1, "b.pdf", [("单项计提坏账准备的应收账款", "12,851,007.45", "1")], page=3),
    ], [_vec(1), _vec(2)])
    # Two-character terms (LIKE path)
    hits = store.lookup_facts("c", "坏账", "期末")
    assert [h["value"] for h in hits] == ["32,239,502.30", "12,851,007.45"]
    assert hits[0]["citation"]["row_label"] == "减：坏账准备"
    assert hits[0]["value_num"] == 32239502.30
    # Three+ character terms (trigram path) give the same substring semantics
    hits = store.lookup_facts("c", "坏账准备", "期初余额")
    assert {h["value"] for h in hits} == {"30,650,191.70", "1"}
    # Filters
    assert [h["value"] for h in store.lookup_facts("c", "坏账", "期末", source="b.pdf")] == ["12,851,007.45"]
    assert [h["value"] for h in store.lookup_facts("c", "坏账", "期末", page=1)] == ["32,239,502.30"]
    assert store.lookup_facts("c", "不存在的行", "期末") == []


def test_lookup_facts_escapes_user_input(store):
    store.upsert([_table_chunk(0, "a.pdf", [("增长率_%", "5%", "4%"), ("其他", "1", "2")])], [_vec(1)])
    # LIKE wildcards in the term are literal, not patterns
    assert [h["value"] for h in store.lookup_facts("c", "_%", "期末")] == ["5%"]
    assert store.lookup_facts("c", "%", "期末") == [] or all(
        "%" in h["citation"]["row_label"] for h in store.lookup_facts("c", "%", "期末"))
    # FTS syntax characters are quoted
    assert store.lookup_facts("c", 'a" OR "b', "期末余额") == []


def test_lookup_facts_normalizes_whitespace(store):
    # Stored label has spaces/fullwidth chars; query has neither
    store.upsert([
        _table_chunk(0, "a.pdf", [("1 年以内", "100", "90"), ("1－2 年", "50", "40")]),
    ], [_vec(1)])
    # Query without space matches "1 年以内"
    hits = store.lookup_facts("c", "1年以内", "期末余额")
    assert [h["value"] for h in hits] == ["100"]
    # Query with ASCII hyphen matches "1－2 年" (fullwidth hyphen normalized to ASCII)
    hits = store.lookup_facts("c", "1-2年", "期末余额")
    assert [h["value"] for h in hits] == ["50"]


def test_lookup_facts_multi_part_terms(store):
    """"/"-separated parts must each appear in the label (any order)."""
    text = ("| 类别 | 期末余额 坏账准备 金额 | 期初余额 坏账准备 金额 |\n|---|---|---|\n"
            "| 合计 | 32,239,502.30 | 30,650,191.70 |\n| 单项计提 | 7,586,126.44 | 4,881,245.42 |")
    store.upsert([_chunk(0, source="a.pdf", text=text,
                         meta={"kind": "table", "table_source": "pdf",
                               "table_id": "page:1:table:0", "page": 1,
                               "table_index": 0, "table_rows": [0, 2]})], [_vec(1)])
    hits = store.lookup_facts("c", "合计", "期末/坏账准备")
    assert [h["value"] for h in hits] == ["32,239,502.30"]
    # Short (LIKE) and long (trigram) parts combine; order does not matter
    assert [h["value"] for h in store.lookup_facts("c", "合计", "坏账准备/期初")] == ["30,650,191.70"]
    # Every part must match: no column has both 期末 and 期初
    assert store.lookup_facts("c", "合计", "期末/期初") == []
    # Empty parts (leading/trailing/double "/") are ignored
    assert len(store.lookup_facts("c", "/合计/", "期末//坏账")) == 1


def test_lookup_facts_group_path_row(store):
    """A grouped row label "累计折旧/本期计提" matches both its parts."""
    text = "| 项目 | 合计 |\n|---|---|\n| 本期计提 | 120.00 |"
    store.upsert([_chunk(0, source="a.pdf", text=text,
                         meta={"kind": "table", "table_source": "pdf",
                               "table_id": "page:1:table:0", "page": 1,
                               "table_index": 0, "table_rows": [0, 1],
                               "row_groups": ["累计折旧"]})], [_vec(1)])
    assert [h["value"] for h in store.lookup_facts("c", "累计折旧/本期计提", "")] == ["120.00"]
    assert [h["value"] for h in store.lookup_facts("c", "本期计提", "合计")] == ["120.00"]
    assert store.lookup_facts("c", "账面原值/本期计提", "") == []


def test_lookup_facts_returns_table_contract_fields(store):
    text = "| 项目 | 金额 |\n|---|---|\n| 收入 | 100 |"
    store.upsert([_chunk(
        0,
        source="book.xlsx",
        text=text,
        meta={"kind": "table", "table_source": "xlsx", "table_id": "sheet:库存",
              "sheet": "库存", "table_index": 0, "table_rows": [0, 1]},
    )], [_vec(1)])
    [hit] = store.lookup_facts("c", "收入", "金额")
    assert hit["citation"]["table_id"] == "sheet:库存"
    assert hit["citation"]["table_source"] == "xlsx"
    assert hit["citation"]["sheet"] == "库存"


def _pchunk(i, text, kind, key, source="p.pdf", **extra):
    meta = {"kind": kind, "parent_kind": kind if kind != "pdf_table" else "table",
            "parent_key": key, **extra}
    return _chunk(i, source=source, text=text, meta=meta)


def test_read_context_by_parent_table_returns_whole_table(store):
    chunks = [
        _pchunk(0, "页面正文", "page", "page:1", page=1),
        _pchunk(1, "表第1行", "pdf_table", "page:1:table:0", page=1, table_index=0),
        _pchunk(2, "表第2行", "pdf_table", "page:1:table:0", page=1, table_index=0),
        _pchunk(3, "另一表", "pdf_table", "page:1:table:1", page=1, table_index=1),
        _pchunk(4, "第2页", "page", "page:2", page=2),
    ]
    store.upsert(chunks, [_vec(i) for i in range(5)])
    got = store.read_context_by_parent("c", chunks[1].id)
    assert [r.text for r in got] == ["表第1行", "表第2行"]


def test_read_context_by_parent_new_table_returns_whole_table(store):
    chunks = [
        _pchunk(0, "docx 表第1行", "table", "docx:table:0"),
        _pchunk(1, "docx 表第2行", "table", "docx:table:0"),
        _pchunk(2, "另一张表", "table", "docx:table:1"),
    ]
    store.upsert(chunks, [_vec(i) for i in range(3)])
    got = store.read_context_by_parent("c", chunks[1].id)
    assert [r.text for r in got] == ["docx 表第1行", "docx 表第2行"]


def test_read_context_by_parent_page_includes_its_tables_only(store):
    chunks = [
        _pchunk(0, "页面正文", "page", "page:1", page=1),
        _pchunk(1, "表第1行", "pdf_table", "page:1:table:0", page=1, table_index=0),
        _pchunk(2, "第10页表", "pdf_table", "page:10:table:0", page=10, table_index=0),
        _pchunk(3, "第2页", "page", "page:2", page=2),
    ]
    store.upsert(chunks, [_vec(i) for i in range(4)])
    got = store.read_context_by_parent("c", chunks[0].id)
    # page:1 must not match page:10 tables
    assert [r.text for r in got] == ["页面正文", "表第1行"]


def test_read_context_by_parent_section_stops_at_sibling_heading(store):
    def sec(i, text, path):
        return _chunk(i, source="d.md", text=text, meta={
            "section_path": path, "parent_kind": "section", "parent_key": f"section:{path}"})
    chunks = [
        sec(0, "3 intro", "第3章"),
        sec(1, "3.1 a", "第3章 > 3.1"),
        sec(2, "3.1 b", "第3章 > 3.1"),
        sec(3, "3.1.1", "第3章 > 3.1 > 3.1.1"),
        sec(4, "3.2", "第3章 > 3.2"),
        sec(5, "4", "第4章"),
    ]
    store.upsert(chunks, [_vec(i) for i in range(6)])
    got = store.read_context_by_parent("c", chunks[1].id)
    assert [r.text for r in got] == ["3.1 a", "3.1 b", "3.1.1"]
    # From the chapter level, children are included but the next chapter is not
    got = store.read_context_by_parent("c", chunks[0].id)
    assert [r.text for r in got] == ["3 intro", "3.1 a", "3.1 b", "3.1.1", "3.2"]


def test_read_context_by_parent_repeated_heading_keeps_anchor_run(store):
    def sec(i, text, path):
        return _chunk(i, source="d.md", text=text, meta={
            "section_path": path, "parent_kind": "section", "parent_key": f"section:{path}"})
    chunks = [sec(0, "附注 A", "附注"), sec(1, "正文", "其他"), sec(2, "附注 B", "附注")]
    store.upsert(chunks, [_vec(i) for i in range(3)])
    assert [r.text for r in store.read_context_by_parent("c", chunks[2].id)] == ["附注 B"]


def test_read_context_by_parent_budget_keeps_anchor_and_nearest(store):
    rows = [_pchunk(i, f"r{i}" + "x" * 98, "pdf_table", "page:1:table:0", page=1, table_index=0)
            for i in range(6)]
    store.upsert(rows, [_vec(i) for i in range(6)])
    got = store.read_context_by_parent("c", rows[3].id, max_chars=300)
    assert [r.chunk_index for r in got] == [2, 3, 4]


def test_read_context_by_parent_without_key_falls_back(store):
    chunks = [_chunk(i, text=f"t{i}") for i in range(4)]
    store.upsert(chunks, [_vec(i) for i in range(4)])
    got = store.read_context_by_parent("c", chunks[2].id)
    assert [r.text for r in got] == ["t1", "t2", "t3"]


def test_inject_parent_key_pipeline():
    from knowmcp.indexing.pipeline import _inject_parent_key
    # pdf_table (legacy)
    m = {"kind": "pdf_table", "page": 2, "table_index": 1}
    _inject_parent_key(m)
    assert m["table_id"] == "page:2:table:1"
    assert m["parent_key"] == "page:2:table:1" and m["parent_kind"] == "table"
    # unified table
    m = {"kind": "table", "table_source": "docx", "table_id": "docx:table:0"}
    _inject_parent_key(m)
    assert m["parent_key"] == "docx:table:0" and m["parent_kind"] == "table"
    # page
    m = {"kind": "page", "page": 3}
    _inject_parent_key(m)
    assert m["parent_key"] == "page:3" and m["parent_kind"] == "page"
    # section via breadcrumb (Markdown)
    m = {"breadcrumb": ["第3章 风险管理", "3.1 流动性"]}
    _inject_parent_key(m)
    assert m["parent_key"] == "section:第3章 风险管理 > 3.1 流动性"
    assert m["section_path"] == "第3章 风险管理 > 3.1 流动性"
    # section via section_path (DOCX multi-level)
    m = {"section_path": "Chapter 1 > 1.1 Details"}
    _inject_parent_key(m)
    assert m["parent_key"] == "section:Chapter 1 > 1.1 Details"
    # section via heading fallback
    m = {"heading": "3.2 信用风险"}
    _inject_parent_key(m)
    assert m["parent_key"] == "section:3.2 信用风险"
    # no matching kind
    m = {"kind": "image"}
    _inject_parent_key(m)
    assert "parent_key" not in m


def test_lookup_facts_filters_by_table_id(store):
    text = "| 项目 | 金额 |\n|---|---|\n| 收入 | 100 |\n"
    chunks = [
        _chunk(
            0,
            source="a.pdf",
            text=text,
            meta={
                "kind": "table",
                "table_source": "pdf",
                "table_id": "page:1:table:0",
                "page": 1,
                "table_index": 0,
                "table_rows": [0, 1],
            },
        ),
        _chunk(
            1,
            source="b.pdf",
            text=text,
            meta={
                "kind": "table",
                "table_source": "pdf",
                "table_id": "page:2:table:0",
                "page": 2,
                "table_index": 0,
                "table_rows": [0, 1],
            },
        ),
    ]
    store.upsert(chunks, [_vec(1), _vec(2)])

    hits = store.lookup_facts("c", "收入", "金额", table_id="page:1:table:0")
    assert len(hits) == 1
    assert hits[0]["citation"]["table_id"] == "page:1:table:0"
    assert hits[0]["citation"]["source_path"] == "a.pdf"

    assert store.lookup_facts(
        "c", "收入", "金额", table_id="missing"
    ) == []
