from __future__ import annotations

import json
import time

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import Implementation

from knowmcp import server
from knowmcp.indexing.state import IndexState
from knowmcp.services.audit import AnswerAuditService
from knowmcp.services.ledger import EvidenceLedger


def _record(audit_id="a1", collection="c") -> dict:
    return {
        "id": audit_id,
        "collection": collection,
        "question": "q",
        "answer": "a",
        "citations": [{"chunk_id": "chunk-1", "quote": "hello", "status": "ok"}],
        "status": "ok",
        "created_at": time.time(),
    }


def test_answer_audit_roundtrip(tmp_path) -> None:
    state = IndexState(tmp_path / "state.db")
    try:
        state.save_answer_audit(_record())
        item = state.get_answer_audit("a1")
        assert item is not None
        assert item["collection"] == "c"
        assert item["citations"][0]["chunk_id"] == "chunk-1"
        assert item["status"] == "ok"
        assert item["feedback"] == []
        assert item["retry"] is None

        listed = state.list_answer_audits("c", 10)
        assert [row["id"] for row in listed] == ["a1"]
        assert state.list_answer_audits("other", 10) == []
        assert state.get_answer_audit("missing") is None
    finally:
        state.close()


def _chunk(app, collection="c") -> str:
    app.pipeline.add_text(
        collection, "Hello world. The answer is 42.", source="notes.txt"
    )
    return app.retrieval.search(collection, "hello", limit=1)[0].id


def test_submit_accepts_quote_present_in_chunk(app) -> None:
    ledger = EvidenceLedger()
    chunk_id = _chunk(app)
    ledger.record(1, [chunk_id])
    service = AnswerAuditService(app.state, app.store, ledger)
    record = service.submit(
        "c", "what is the answer?", "42",
        [{"chunk_id": chunk_id, "quote": "the answer is 42"}],
        session_key=1,
    )
    assert record["status"] == "ok"
    assert record["citations"][0]["status"] == "ok"
    assert record["citations"][0]["source_path"] == "notes.txt"
    assert service.get(record["id"])["status"] == "ok"


def test_submit_flags_chunk_not_retrieved(app) -> None:
    service = AnswerAuditService(app.state, app.store, EvidenceLedger())
    chunk_id = _chunk(app)
    record = service.submit(
        "c", "q", "a", [chunk_id], session_key=1
    )
    assert record["status"] == "invalid"
    assert record["citations"][0]["status"] == "not_retrieved"


def test_submit_without_session_marks_unavailable(app) -> None:
    service = AnswerAuditService(app.state, app.store, EvidenceLedger())
    chunk_id = _chunk(app)
    record = service.submit("c", "q", "a", [chunk_id])
    assert record["status"] == "ok"
    assert record["citations"][0]["status"] == "session_unavailable"


def test_submit_flags_fabricated_quote(app) -> None:
    service = AnswerAuditService(app.state, app.store)
    chunk_id = _chunk(app)
    record = service.submit(
        "c", "q", "a",
        [{"chunk_id": chunk_id, "quote": "this sentence is not there"}],
    )
    assert record["status"] == "invalid"
    assert record["citations"][0]["status"] == "quote_mismatch"


def test_submit_flags_missing_chunk(app) -> None:
    service = AnswerAuditService(app.state, app.store)
    record = service.submit("c", "q", "a", [{"chunk_id": "missing"}])
    assert record["status"] == "invalid"
    assert record["citations"][0]["status"] == "chunk_not_found"


def test_submit_partial_and_list(app) -> None:
    ledger = EvidenceLedger()
    chunk_id = _chunk(app)
    ledger.record(1, [chunk_id])
    service = AnswerAuditService(app.state, app.store, ledger)
    record = service.submit(
        "c", "q", "a", [chunk_id, {"chunk_id": "missing"}], session_key=1
    )
    assert record["status"] == "partial"
    listed = service.list("c", 10)
    assert listed["count"] == 1
    assert listed["audits"][0]["id"] == record["id"]


def test_submit_without_citations_is_invalid(app) -> None:
    service = AnswerAuditService(app.state, app.store)
    record = service.submit("c", "q", "a", [])
    assert record["status"] == "invalid"
    assert record["citations"] == []


@pytest.mark.asyncio
async def test_submit_answer_tool(app, monkeypatch) -> None:
    monkeypatch.setattr(server, "get_app", lambda: app)
    app.pipeline.add_text(
        "c", "Hello world. The answer is 42.", source="notes.txt"
    )
    results = await server.search("c", "hello")
    chunk_id = results["results"][0]["citation"]["chunk_id"]
    record = await server.submit_answer(
        "c", "q", "42", [{"chunk_id": chunk_id, "quote": "the answer is 42"}]
    )
    assert record["status"] == "ok"

    listed = await server.list_answer_audits("c")
    assert listed["count"] == 1
    assert listed["audits"][0]["id"] == record["id"]

    got = await server.get_answer_audit(record["id"])
    assert got["id"] == record["id"]
    assert (await server.get_answer_audit("missing"))["status"] == "not_found"


def _payload(result) -> dict:
    return json.loads(result.content[0].text)


@pytest.mark.asyncio
async def test_mcp_session_ledger(app, monkeypatch) -> None:
    monkeypatch.setattr(server, "get_app", lambda: app)
    app.pipeline.add_text(
        "c", "Hello world. The answer is 42.", source="notes.txt"
    )
    app.pipeline.add_text("other", "Unrelated text.", source="other.txt")
    unseen = app.retrieval.search("other", "unrelated", limit=1)[0].id

    async with create_connected_server_and_client_session(server.mcp) as client:
        await client.initialize()
        searched = _payload(await client.call_tool(
            "search", {"collection": "c", "query": "hello"}
        ))
        chunk_id = searched["results"][0]["citation"]["chunk_id"]
        good = _payload(await client.call_tool("submit_answer", {
            "collection": "c", "question": "q", "answer": "42",
            "citations": [{"chunk_id": chunk_id, "quote": "the answer is 42"}],
        }))
        assert good["status"] == "ok"
        assert good["citations"][0]["status"] == "ok"
        assert good["feedback"] == []
        assert good["retry"]["attempt"] == 1
        assert good["retry"]["retryable"] is False

        bad = _payload(await client.call_tool("submit_answer", {
            "collection": "other", "question": "q", "answer": "a",
            "citations": [unseen],
        }))
        assert bad["citations"][0]["status"] == "not_retrieved"

    # The same client app reconnects: the ledger survives the new connection.
    async with create_connected_server_and_client_session(server.mcp) as client:
        await client.initialize()
        fresh = _payload(await client.call_tool("submit_answer", {
            "collection": "c", "question": "q", "answer": "42",
            "citations": [chunk_id],
        }))
        assert fresh["citations"][0]["status"] == "ok"

    # A different client app has its own scope.
    async with create_connected_server_and_client_session(
        server.mcp,
        client_info=Implementation(name="other-client", version="1.0"),
    ) as client:
        await client.initialize()
        other = _payload(await client.call_tool("submit_answer", {
            "collection": "c", "question": "q", "answer": "42",
            "citations": [chunk_id],
        }))
        assert other["citations"][0]["status"] == "not_retrieved"


@pytest.mark.asyncio
async def test_search_across_records_evidence_ledger(app, monkeypatch) -> None:
    monkeypatch.setattr(server, "get_app", lambda: app)
    app.pipeline.add_text(
        "c", "Hello world. The answer is 42.", source="notes.txt"
    )

    async with create_connected_server_and_client_session(server.mcp) as client:
        await client.initialize()
        searched = _payload(await client.call_tool(
            "search_across", {"collections": ["c"], "query": "hello"}
        ))
        chunk_id = searched["results"][0]["citation"]["chunk_id"]
        audited = _payload(await client.call_tool("submit_answer", {
            "collection": "c", "question": "q", "answer": "42",
            "citations": [{"chunk_id": chunk_id, "quote": "the answer is 42"}],
        }))
        assert audited["citations"][0]["status"] == "ok"


def test_answer_audit_persists_after_reopen(tmp_path) -> None:
    path = tmp_path / "state.db"
    state = IndexState(path)
    state.save_answer_audit(_record())
    state.close()
    state = IndexState(path)
    try:
        assert state.get_answer_audit("a1")["status"] == "ok"
    finally:
        state.close()


def test_answer_audits_list_newest_first(tmp_path) -> None:
    state = IndexState(tmp_path / "state.db")
    try:
        old = _record("old")
        old["created_at"] = 1.0
        new = _record("new")
        new["created_at"] = 2.0
        state.save_answer_audit(old)
        state.save_answer_audit(new)
        assert [row["id"] for row in state.list_answer_audits(None, 10)] == ["new", "old"]
    finally:
        state.close()


def _add_text(app, text: str, query: str, collection: str = "c") -> str:
    app.pipeline.add_text(collection, text, source=f"notes-{query}.txt")
    return app.retrieval.search(collection, query, limit=1)[0].id


def test_claim_support_supported(app) -> None:
    service = AnswerAuditService(app.state, app.store)
    chunk_id = _add_text(
        app,
        "本期计提坏账准备 12,851,007.45 元。应收账款余额为 168,038,519.79 元。",
        "坏账准备",
    )
    record = service.submit(
        "c",
        "q",
        "本期计提坏账准备 12,851,007.45 元。",
        [{"chunk_id": chunk_id}],
    )
    assert record["status"] == "ok"
    assert record["support"]["status"] == "supported"
    assert record["claims"][0]["status"] == "supported"
    assert record["warning"] is None


def test_claim_support_unsupported_number_sets_partial(app) -> None:
    service = AnswerAuditService(app.state, app.store)
    chunk_id = _add_text(
        app,
        "本期计提坏账准备 12,851,007.45 元。应收账款余额为 168,038,519.79 元。",
        "坏账准备",
    )
    record = service.submit(
        "c",
        "q",
        "应收账款余额为 200,000,000 元。",
        [{"chunk_id": chunk_id}],
    )
    assert record["status"] == "partial"
    assert record["support"]["status"] == "unsupported"
    assert record["claims"][0]["status"] == "unsupported"
    assert record["claims"][0]["missing_numbers"] == ["200000000"]
    assert record["warning"]


def test_claim_support_unit_mismatch(app) -> None:
    service = AnswerAuditService(app.state, app.store)
    chunk_id = _add_text(
        app, "本期计提坏账准备 12,851,007.45 元。", "坏账准备"
    )
    record = service.submit(
        "c",
        "q",
        "本期计提坏账准备 12,851,007.45 万元。",
        [{"chunk_id": chunk_id}],
    )
    assert record["support"]["status"] == "unsupported"
    assert record["claims"][0]["reason"] == "unit_mismatch"
    assert record["claims"][0]["unit_mismatches"][0]["number"] == "12851007.45"


def test_claim_support_per_claim_citations(app) -> None:
    service = AnswerAuditService(app.state, app.store)
    alpha = _add_text(app, "Alpha is 42.", "Alpha")
    beta = _add_text(app, "Beta is 99.", "Beta")
    record = service.submit(
        "c",
        "q",
        "Alpha is 42. Beta is 99.",
        [],
        claims=[
            {"text": "Alpha is 42.", "citations": [alpha]},
            {"text": "Beta is 99.", "citations": [beta]},
        ],
    )
    assert record["support"]["status"] == "supported"
    assert [claim["status"] for claim in record["claims"]] == [
        "supported",
        "supported",
    ]
    assert len(record["citations"]) == 2


def test_claim_support_claim_not_in_answer(app) -> None:
    service = AnswerAuditService(app.state, app.store)
    chunk_id = _add_text(app, "Alpha is 42.", "Alpha")
    record = service.submit(
        "c",
        "q",
        "Alpha is 42.",
        [chunk_id],
        claims=[{"text": "Gamma is 7.", "citations": [chunk_id]}],
    )
    assert record["support"]["status"] == "unchecked"
    assert record["claims"][0]["reason"] == "claim_not_in_answer"


def test_claim_support_auto_split_fallback(app) -> None:
    service = AnswerAuditService(app.state, app.store)
    chunk_id = _add_text(app, "Alpha is 42.", "Alpha")
    record = service.submit(
        "c",
        "q",
        "Alpha is 42. Gamma is 7.",
        [chunk_id],
    )
    assert [claim["status"] for claim in record["claims"]] == [
        "supported",
        "unsupported",
    ]
    assert record["support"]["status"] == "unsupported"
    assert record["status"] == "partial"


def test_claim_support_persists(app) -> None:
    service = AnswerAuditService(app.state, app.store)
    chunk_id = _add_text(app, "Alpha is 42.", "Alpha")
    record = service.submit("c", "q", "Alpha is 43.", [chunk_id])
    stored = service.get(record["id"])
    assert stored is not None
    assert stored["support"]["status"] == "unsupported"
    assert stored["claims"][0]["missing_numbers"] == ["43"]
    listed = service.list("c", 10)
    assert listed["audits"][0]["support"]["status"] == "unsupported"


@pytest.mark.asyncio
async def test_submit_answer_tool_with_claims(app, monkeypatch) -> None:
    monkeypatch.setattr(server, "get_app", lambda: app)
    chunk_id = _add_text(app, "Alpha is 42.", "Alpha")
    record = await server.submit_answer(
        "c",
        "q",
        "Alpha is 42.",
        [chunk_id],
        claims=[{"text": "Alpha is 42.", "citations": [chunk_id]}],
    )
    assert record["status"] == "ok"
    assert record["support"]["status"] == "supported"
    got = await server.get_answer_audit(record["id"])
    assert got["claims"][0]["status"] == "supported"


def test_ledger_survives_new_audit_service(app) -> None:
    chunk_id = _chunk(app)
    first = EvidenceLedger(app.state)
    first.record("scope-a", [chunk_id])

    service = AnswerAuditService(app.state, app.store, EvidenceLedger(app.state))
    record = service.submit(
        "c", "q", "42", [chunk_id], session_key="scope-a"
    )
    assert record["citations"][0]["status"] == "ok"

    other = service.submit(
        "c", "q", "42", [chunk_id], session_key="scope-b"
    )
    assert other["citations"][0]["status"] == "not_retrieved"


TABLE_MD = (
    "| 项目 | 2025年 | 2024年 |\n"
    "|---|---|---|\n"
    "| 营业收入 | 12.3亿元 | 10.1亿元 |\n"
    "| 净利润 | 2.1亿元 | 1.8亿元 |\n"
)


def _table_chunk(app, tmp_path, md: str = TABLE_MD, source: str = "table.md") -> str:
    path = tmp_path / source
    path.write_text(md, encoding="utf-8")
    app.pipeline.index_path("c", path)
    return app.retrieval.search("c", "营业收入", limit=1)[0].id


def test_table_claim_supported_and_inferred_table_id(app, tmp_path) -> None:
    chunk_id = _table_chunk(app, tmp_path)
    answer = "2025年营业收入为 12.3 亿元。"
    record = app.audit.submit(
        "c",
        "2025年营业收入是多少？",
        answer,
        [chunk_id],
        claims=[
            {
                "text": answer,
                "citations": [chunk_id],
                "table": {"row": "营业收入", "col": "2025年", "value": "12.3亿元"},
            }
        ],
    )
    assert record["status"] == "ok"
    assert record["support"]["status"] == "supported"
    claim = record["claims"][0]
    assert claim["table_check"]["value"] == "12.3亿元"
    assert claim["table_check"]["matched_table_id"] == "markdown:table:0"
    stored = app.audit.get(record["id"])
    assert stored["claims"][0]["table_check"]["value"] == "12.3亿元"


def test_table_claim_value_mismatch(app, tmp_path) -> None:
    chunk_id = _table_chunk(app, tmp_path)
    answer = "2025年营业收入为 13 亿元。"
    record = app.audit.submit(
        "c",
        "q",
        answer,
        [chunk_id],
        claims=[
            {
                "text": answer,
                "citations": [chunk_id],
                "table": {"row": "营业收入", "col": "2025年", "value": "13亿元"},
            }
        ],
    )
    assert record["status"] == "partial"
    assert record["support"]["status"] == "unsupported"
    assert record["claims"][0]["reason"] == "cell_value_mismatch"
    assert record["claims"][0]["missing_numbers"] == ["13"]


def test_table_citation_without_coordinates_is_partial(app, tmp_path) -> None:
    chunk_id = _table_chunk(app, tmp_path)
    answer = "2025年营业收入为 12.3 亿元。"
    record = app.audit.submit("c", "q", answer, [chunk_id])
    assert record["status"] == "partial"
    assert record["support"]["status"] == "partial"
    assert record["claims"][0]["reason"] == "unverified_cell"


def test_table_claim_without_facts_service_is_partial(app, tmp_path) -> None:
    chunk_id = _table_chunk(app, tmp_path)
    service = AnswerAuditService(app.state, app.store)
    answer = "2025年营业收入为 12.3 亿元。"
    record = service.submit(
        "c",
        "q",
        answer,
        [chunk_id],
        claims=[
            {
                "text": answer,
                "citations": [chunk_id],
                "table": {"row": "营业收入", "col": "2025年", "value": "12.3亿元"},
            }
        ],
    )
    assert record["support"]["status"] == "partial"
    assert record["claims"][0]["reason"] == "table_facts_unavailable"


@pytest.mark.asyncio
async def test_submit_answer_tool_with_table_claim(app, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(server, "get_app", lambda: app)
    chunk_id = _table_chunk(app, tmp_path)
    answer = "2025年营业收入为 12.3 亿元。"
    record = await server.submit_answer(
        "c",
        "q",
        answer,
        [chunk_id],
        claims=[
            {
                "text": answer,
                "citations": [chunk_id],
                "table": {"row": "营业收入", "col": "2025年", "value": "12.3亿元"},
            }
        ],
    )
    assert record["status"] == "ok"
    assert record["claims"][0]["table_check"]["value"] == "12.3亿元"
