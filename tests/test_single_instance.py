from __future__ import annotations

import os
import time

from engine.single_instance import SingleInstanceLock


def _unique_name(prefix: str = "PhoenixMacroTest") -> str:
    return f"{prefix}_{os.getpid()}_{time.time_ns()}"


def test_single_instance_lock_blocks_second_and_allows_after_release() -> None:
    name = _unique_name()
    first = SingleInstanceLock(name)
    second = SingleInstanceLock(name)
    third = SingleInstanceLock(name)
    try:
        assert first.acquire() is True
        assert first.acquired is True
        assert first.acquire() is True  # re-entrant on the same object
        assert second.acquire() is False
        assert second.acquired is False
        first.release()
        assert first.acquired is False
        assert second.acquire() is True
        assert third.acquire() is False
        second.release()
        assert third.acquire() is True
        third.release()
        third.release()  # double release is safe
    finally:
        first.release()
        second.release()
        third.release()


def test_single_instance_lock_context_manager_and_name_sanitising() -> None:
    name = _unique_name("Some App/Name with spaces!")
    lock = SingleInstanceLock(name)
    assert "/" not in lock.name and " " not in lock.name
    with lock:
        assert lock.acquired is True
        other = SingleInstanceLock(name)
        assert other.acquire() is False
        other.release()
    assert lock.acquired is False
    other = SingleInstanceLock(name)
    assert other.acquire() is True
    other.release()
