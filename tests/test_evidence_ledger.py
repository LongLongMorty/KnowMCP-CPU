from __future__ import annotations

from knowmcp.indexing.state import IndexState
from knowmcp.services import ledger as ledger_module
from knowmcp.services.ledger import EvidenceLedger


def test_ledger_remembers_and_isolates_sessions() -> None:
    ledger = EvidenceLedger()
    ledger.record(1, ["a", "b"])
    ledger.record(2, ["c"])
    assert ledger.contains(1, "a")
    assert ledger.contains(1, "b")
    assert ledger.contains(2, "c")
    assert not ledger.contains(1, "c")
    assert not ledger.contains(3, "a")
    assert not ledger.contains(None, "a")


def test_ledger_ignores_missing_session() -> None:
    ledger = EvidenceLedger()
    ledger.record(None, ["a"])
    assert not ledger.contains(None, "a")


def test_ledger_evicts_oldest_over_cap() -> None:
    ledger = EvidenceLedger(max_per_session=3)
    ledger.record(1, ["a", "b", "c", "d"])
    assert not ledger.contains(1, "a")
    assert ledger.contains(1, "b")
    assert ledger.contains(1, "d")


def test_ledger_expires_entries(monkeypatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(ledger_module.time, "time", lambda: now[0])
    ledger = EvidenceLedger(ttl_seconds=10)
    ledger.record(1, ["a"])
    now[0] += 5
    assert ledger.contains(1, "a")
    now[0] += 6
    assert not ledger.contains(1, "a")


def test_ledger_clear() -> None:
    ledger = EvidenceLedger()
    ledger.record(1, ["a"])
    ledger.clear()
    assert not ledger.contains(1, "a")


def test_state_evidence_persists_and_isolates(tmp_path) -> None:
    path = tmp_path / "state.db"
    first = IndexState(path)
    try:
        first.record_evidence(
            "client-a", ["chunk-a"], 100.0, max_per_scope=500, ttl_seconds=100
        )
        assert first.contains_evidence("client-a", "chunk-a", cutoff=50.0)
        assert not first.contains_evidence("client-b", "chunk-a", cutoff=50.0)
    finally:
        first.close()

    reopened = IndexState(path)
    try:
        assert reopened.contains_evidence("client-a", "chunk-a", cutoff=50.0)
    finally:
        reopened.close()


def test_state_evidence_expires(tmp_path) -> None:
    state = IndexState(tmp_path / "state.db")
    try:
        state.record_evidence(
            "client-a", ["chunk-a"], 100.0, max_per_scope=500, ttl_seconds=10
        )
        assert state.contains_evidence("client-a", "chunk-a", cutoff=101.0) is False
        assert state.contains_evidence("client-a", "chunk-a", cutoff=0.0) is False
    finally:
        state.close()


def test_state_evidence_caps_oldest_entries(tmp_path) -> None:
    state = IndexState(tmp_path / "state.db")
    try:
        state.record_evidence(
            "client-a",
            ["chunk-a", "chunk-b", "chunk-c", "chunk-d"],
            100.0,
            max_per_scope=3,
            ttl_seconds=0,
        )
        assert state.contains_evidence("client-a", "chunk-a", cutoff=None) is False
        assert state.contains_evidence("client-a", "chunk-b", cutoff=None) is True
        assert state.contains_evidence("client-a", "chunk-c", cutoff=None) is True
        assert state.contains_evidence("client-a", "chunk-d", cutoff=None) is True
    finally:
        state.close()


def test_state_evidence_clear_scope_and_all(tmp_path) -> None:
    state = IndexState(tmp_path / "state.db")
    try:
        state.record_evidence(
            "client-a", ["chunk-a"], 100.0, max_per_scope=500, ttl_seconds=0
        )
        state.record_evidence(
            "client-b", ["chunk-b"], 100.0, max_per_scope=500, ttl_seconds=0
        )
        state.clear_evidence("client-a")
        assert not state.contains_evidence("client-a", "chunk-a", cutoff=None)
        assert state.contains_evidence("client-b", "chunk-b", cutoff=None)
        state.clear_evidence()
        assert not state.contains_evidence("client-b", "chunk-b", cutoff=None)
    finally:
        state.close()


def test_ledger_persists_with_state(tmp_path) -> None:
    state = IndexState(tmp_path / "state.db")
    try:
        ledger = EvidenceLedger(state)
        ledger.record("client-a", ["a", "b"])
        assert ledger.contains("client-a", "a")
        assert ledger.contains("client-a", "b")
        assert not ledger.contains("client-b", "a")

        other = EvidenceLedger(state)
        assert other.contains("client-a", "a")
    finally:
        state.close()


def test_ledger_persistent_expires(tmp_path, monkeypatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(ledger_module.time, "time", lambda: now[0])
    state = IndexState(tmp_path / "state.db")
    try:
        ledger = EvidenceLedger(state, ttl_seconds=10)
        ledger.record("client-a", ["a"])
        now[0] += 5
        assert ledger.contains("client-a", "a")
        now[0] += 6
        assert not ledger.contains("client-a", "a")
    finally:
        state.close()


def test_ledger_persistent_cap(tmp_path) -> None:
    state = IndexState(tmp_path / "state.db")
    try:
        ledger = EvidenceLedger(state, max_per_session=3)
        ledger.record("client-a", ["a", "b", "c", "d"])
        assert not ledger.contains("client-a", "a")
        assert ledger.contains("client-a", "b")
        assert ledger.contains("client-a", "d")
    finally:
        state.close()


def test_ledger_non_string_key_stays_in_memory(tmp_path) -> None:
    state = IndexState(tmp_path / "state.db")
    try:
        ledger = EvidenceLedger(state)
        ledger.record(1, ["a"])
        assert ledger.contains(1, "a")
        assert not state.contains_evidence("1", "a", cutoff=None)
    finally:
        state.close()


def test_ledger_clear_persistent(tmp_path) -> None:
    state = IndexState(tmp_path / "state.db")
    try:
        ledger = EvidenceLedger(state)
        ledger.record("client-a", ["a"])
        ledger.clear()
        assert not EvidenceLedger(state).contains("client-a", "a")
    finally:
        state.close()
