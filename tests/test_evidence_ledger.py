from __future__ import annotations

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
