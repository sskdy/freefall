import asyncio
from dataclasses import asdict

import pytest

from freefall import desktop
from freefall.window_session import WindowId, WindowTarget


@pytest.mark.parametrize("exc,reason", [
    (ConnectionResetError(), "network"), (TimeoutError(), "network"),
    (ValueError("connection error"), None), (RuntimeError("closed"), None),
    (PermissionError(), None),
])
def test_recover_by_failure_type(exc, reason):
    from freefall.desktop_health import retry_reason
    assert retry_reason(exc) == reason


def test_no_secrets_or_exceptions_in_report(monkeypatch):
    from freefall import desktop_health as health

    def fail():
        raise RuntimeError("private detail")

    monkeypatch.setattr(health, "checks", lambda: {"test": fail, "ok": lambda: "yes"})
    results = health.report()
    assert [r["ok"] for r in results] == [False, True]
    assert "private detail" not in str(results)


@pytest.mark.parametrize("raw", [True, "repeat", [{"role": "system", "text": "go"}],
                                  [{"role": "user", "text": "x" * 10000}]])
def test_invalid_recovery_context(raw):
    from freefall.desktop_health import context
    with pytest.raises(ValueError):
        context(raw)


def test_recovery_context_is_history_only():
    from freefall.desktop_health import context
    assert context([]) == ""
    history = context([dict(role="user", text="打开文件"), dict(role="agent", text="已打开")])
    assert "打开文件" in history and "已打开" in history and "never" in history.lower()


@pytest.mark.parametrize("still_owned", [True, False])
def test_owned_popup_requires_revalidation(monkeypatch, still_owned):
    from freefall import window_session as ws

    root = WindowId(hwnd=1, pid=11, thread=12, started=13)
    other = WindowId(hwnd=2, pid=21, thread=22, started=23)
    decisions = iter((True, still_owned))
    monkeypatch.setattr(ws, "owned_popup", lambda parent, child: next(decisions))
    monkeypatch.setattr(ws, "choices", lambda: [dict(window=asdict(other), title="dialog")])
    monkeypatch.setattr(ws, "bind", lambda w: WindowTarget(w, (0, 0, 10, 10)))

    def send(event):
        if event["type"] == "confirm":
            assert "其他进程" in event["choices"][0]
            ui.receive(dict(id=event["id"], allow=True, choice=0))

    ui = desktop.Desktop(send)
    ui.targets = [ws.bind(root)]
    assert asyncio.run(ui.discover()) is still_owned
    assert len(ui.targets) == 1 + still_owned
    assert ui.active_window == 1


@pytest.mark.parametrize("code,retry", [(1000, False), (1006, True), (1008, False), (1013, True)])
def test_retryable_transport_codes(code, retry):
    from freefall.desktop_health import transient_close
    assert transient_close(code) is retry


def test_reconnected_tools_wait_for_new_speech():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from freefall.desktop_live import ActingAgent
    from freefall.live.base import LiveEvent

    agent = SimpleNamespace(s=SimpleNamespace(awaiting_speech=True), _reply=AsyncMock())
    event = LiveEvent("tool_call", name="act", call_id="old")
    asyncio.run(ActingAgent._on_event(agent, event))
    assert not agent._reply.await_args.args[1]["ok"]
