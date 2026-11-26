"""Issue #292: the Flame hook never calls ``schedule_idle_event`` off Flame's thread.

Flame 2027.1 deadlocked (portofino, 2026-11-26) when the HTTP request thread,
holding the GIL, called ``flame.schedule_idle_event`` while Flame's thread was
dispatching the idle queue and waiting for the GIL. The request thread now
hands the callable to Flame's thread as a queued Qt signal; the slot calls
``schedule_idle_event`` there. Without Qt the direct call is the fallback.
"""

from __future__ import annotations

import importlib.util
import sys
import threading
from pathlib import Path
from types import ModuleType

import pytest

_BRIDGE_PATH = (
    Path(__file__).parent.parent / "flame_hooks" / "forge_bridge" / "scripts" / "forge_bridge.py"
)


@pytest.fixture
def bridge():
    spec = importlib.util.spec_from_file_location("forge_bridge_poster_test", _BRIDGE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def fake_flame(monkeypatch):
    flame = ModuleType("flame")
    flame.scheduled = []
    flame.schedule_idle_event = lambda fn: (flame.scheduled.append(
        threading.current_thread().name), fn())
    monkeypatch.setitem(sys.modules, "flame", flame)
    return flame


def test_without_qt_the_direct_call_is_the_fallback(bridge, fake_flame, monkeypatch):
    monkeypatch.setattr(bridge, "_main_thread_poster", lambda: None)
    result = bridge._exec_on_main_thread("print(6 * 7)", timeout=2)
    assert result["stdout"].strip() == "42"
    assert len(fake_flame.scheduled) == 1


def test_with_a_poster_the_request_thread_only_emits(bridge, fake_flame, monkeypatch):
    """The request thread emits; it never calls schedule_idle_event itself."""
    emitted = []

    class Signal:
        def emit(self, fn):
            emitted.append(threading.current_thread().name)
            # Flame's thread, later: the slot schedules, then the idle event runs.
            threading.Thread(target=lambda: fake_flame.schedule_idle_event(fn),
                             name="flame-main").start()

    class Poster:
        call = Signal()

    monkeypatch.setattr(bridge, "_main_thread_poster", lambda: Poster())
    caller = {}

    def request():
        caller["result"] = bridge._exec_on_main_thread("print('ok')", timeout=2)

    t = threading.Thread(target=request, name="http-request")
    t.start()
    t.join(5)
    assert caller["result"]["stdout"].strip() == "ok"
    assert emitted == ["http-request"]
    assert fake_flame.scheduled == ["flame-main"]  # never from the request thread


def test_typed_operations_go_the_same_way(bridge, fake_flame, monkeypatch):
    calls = []

    class Signal:
        def emit(self, fn):
            calls.append("emit")
            fn()

    class Poster:
        call = Signal()

    monkeypatch.setattr(bridge, "_main_thread_poster", lambda: Poster())
    out = bridge._exec_typed_operation_on_main_thread(lambda p: p * 2, 21, timeout=2)
    assert out == {"result": 42}
    assert calls == ["emit"] and fake_flame.scheduled == []


def test_no_request_path_calls_schedule_idle_event_directly():
    source = _BRIDGE_PATH.read_text()
    assert source.count("schedule_idle_event(fn)") == 2  # the slot, and the no-Qt fallback
    assert "schedule_idle_event(_run)" not in source
