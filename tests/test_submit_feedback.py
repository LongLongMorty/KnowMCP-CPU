from __future__ import annotations

from knowmcp.services.attempts import SubmitAttemptTracker
from knowmcp.services.audit import AnswerAuditService
from knowmcp.services.ledger import EvidenceLedger


def _chunk(app, text: str, query: str) -> str:
    app.pipeline.add_text("c", text, source="notes.txt")
    return app.retrieval.search("c", query, limit=1)[0].id


def _service(
    app,
    ledger: EvidenceLedger | None = None,
    attempts: SubmitAttemptTracker | None = None,
) -> AnswerAuditService:
    return AnswerAuditService(
        app.state,
        app.store,
        ledger or EvidenceLedger(),
        attempts=attempts or SubmitAttemptTracker(),
    )


def test_feedback_explains_missing_number(app) -> None:
    chunk_id = _chunk(
        app, "Acme 2025 revenue was 1200万元 and profit was 0.15亿元.", "revenue"
    )
    ledger = EvidenceLedger()
    service = _service(app, ledger)
    ledger.record("client-a", [chunk_id])
    claim = "Acme 2025 revenue was 1500万元"

    record = service.submit(
        "c",
        "What was revenue?",
        claim,
        [{"chunk_id": chunk_id}],
        [{"text": claim, "citations": [chunk_id]}],
        session_key="client-a",
    )

    assert record["status"] == "partial"
    feedback = [item for item in record["feedback"] if item["scope"] == "claim"]
    assert len(feedback) == 1
    item = feedback[0]
    assert item["claim_index"] == 1
    assert item["reason"] == "missing_numbers"
    assert item["missing_numbers"] == ["1500"]
    assert item["severity"] == "hard"
    assert "1500" in item["message"]
    assert "1200" in item["message"]
    assert "exact source number" in item["suggested_action"]
    assert record["retry"] == {
        "attempt": 1,
        "max_attempts": 3,
        "retryable": True,
        "do_not_retry": False,
        "next_action": (
            f"{item['message']} {item['suggested_action']}"
        ),
    }

    persisted = service.get(record["id"])
    assert persisted is not None
    assert persisted["feedback"] == record["feedback"]
    assert persisted["retry"] == record["retry"]


def test_quote_mismatch_feedback_suggests_source_quote(app) -> None:
    chunk_id = _chunk(app, "Hello world. The answer is 42.", "hello")
    service = _service(app)

    record = service.submit(
        "c",
        "What is the answer?",
        "42",
        [{"chunk_id": chunk_id, "quote": "the answer is forty-two"}],
        session_key="client-a",
    )

    assert record["status"] == "invalid"
    assert record["citations"][0]["status"] == "quote_mismatch"
    feedback = [item for item in record["feedback"] if item["scope"] == "citation"]
    assert len(feedback) == 1
    item = feedback[0]
    assert item["status"] == "quote_mismatch"
    assert item["severity"] == "soft"
    assert "exact source quote" in item["suggested_action"]
    assert item["suggested_quote"]
    assert item["suggested_quote"] in "Hello world. The answer is 42."


def test_attempts_exhaust_and_reset_on_success(app) -> None:
    chunk_id = _chunk(
        app, "Acme 2025 revenue was 1200万元 and profit was 0.15亿元.", "revenue"
    )
    tracker = SubmitAttemptTracker(max_attempts=3)
    ledger = EvidenceLedger()
    service = _service(app, ledger, tracker)
    ledger.record("client-a", [chunk_id])
    bad = "Acme 2025 revenue was 1500万元"
    good = "Acme 2025 revenue was 1200万元"
    question = "What was revenue?"

    attempts = []
    last = None
    for _ in range(3):
        last = service.submit(
            "c",
            question,
            bad,
            [{"chunk_id": chunk_id}],
            [{"text": bad, "citations": [chunk_id]}],
            session_key="client-a",
        )
        attempts.append(last["retry"]["attempt"])

    assert attempts == [1, 2, 3]
    assert last is not None
    assert last["status"] != "ok"
    assert last["retry"]["retryable"] is False
    assert last["retry"]["do_not_retry"] is True
    assert "Stop retrying" in last["retry"]["next_action"]

    recovered = service.submit(
        "c",
        question,
        good,
        [{"chunk_id": chunk_id}],
        [{"text": good, "citations": [chunk_id]}],
        session_key="client-a",
    )
    assert recovered["status"] == "ok"
    assert recovered["retry"]["retryable"] is False
    assert recovered["retry"]["do_not_retry"] is False
    assert recovered["feedback"] == []

    fresh = service.submit(
        "c",
        question,
        good,
        [{"chunk_id": chunk_id}],
        [{"text": good, "citations": [chunk_id]}],
        session_key="client-a",
    )
    assert fresh["status"] == "ok"
    assert fresh["retry"]["attempt"] == 1


def test_attempt_tracker_is_per_scope_and_resets() -> None:
    tracker = SubmitAttemptTracker(max_attempts=3)
    assert tracker.begin("a", "c", "q") == 1
    assert tracker.begin("a", "c", "q") == 2
    assert tracker.begin("b", "c", "q") == 1
    tracker.reset("a", "c", "q")
    assert tracker.begin("a", "c", "q") == 1
    assert tracker.begin(None, "c", "q") == 1
