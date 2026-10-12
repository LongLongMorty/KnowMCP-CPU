from __future__ import annotations

import os

import pytest

from knowmcp.indexing.cpu_priority import (
    get_process_priority,
    indexing_priority,
    low_priority_value,
)


def test_indexing_priority_lowers_and_restores():
    original = get_process_priority()
    if original is None:
        pytest.skip("process priority control unsupported on this platform")
    with indexing_priority(True):
        during = get_process_priority()
    after = get_process_priority()
    assert during == low_priority_value()
    if os.name != "nt" and after != original:
        pytest.skip("raising priority back needs CAP_SYS_NICE on POSIX")
    assert after == original


def test_indexing_priority_disabled_is_noop():
    original = get_process_priority()
    with indexing_priority(False):
        assert get_process_priority() == original
    assert get_process_priority() == original


def test_nested_indexing_priority_stays_low_until_last_exit():
    original = get_process_priority()
    if original is None:
        pytest.skip("process priority control unsupported on this platform")
    with indexing_priority(True):
        with indexing_priority(True):
            assert get_process_priority() == low_priority_value()
        # Inner exit must not restore while an outer run is still active.
        assert get_process_priority() == low_priority_value()
    if os.name == "nt" or get_process_priority() == original:
        assert get_process_priority() == original
