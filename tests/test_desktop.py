"""Desktop sessions use the same command mapping and gate as the CLI."""

import asyncio
import json
import os
import sys

import pytest

from freefall.act.events import OSEvent
from freefall.act.executor import ExecResult
from freefall.commands import Command
from freefall.desktop import Desktop, prepare, session
from freefall.types import DisplayGeometry, Frame
from test_voice_local import _fake_capture


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {},
        {"text": " "},
        {"text": 3},
        {"text": "x", "live": "false"},
        {"text": "x", "live": True, "provider": "Fake:demo"},
        {"text": "x", "live": True, "guide": True, "provider": "ollama:model"},
    ],
)
def test_invalid_request(raw):
    with pytest.raises(ValueError):
        prepare(raw)


def test_demo_is_offline_and_dry(monkeypatch):
    monkeypatch.setenv("FREEFALL_PROVIDER", "openai:any")
    args, cfg = prepare({"text": "  试一下  ", "provider": "fake:demo"})
    assert args.text == "试一下" and not args.live
    assert cfg.decider == "local" and cfg.provider == "fake:demo" and cfg.dry_run


def test_real_control_requires_explicit_bool_and_monitor(monkeypatch):
    monkeypatch.setenv("FREEFALL_CONFIRMATIONS", "false")
    args, cfg = prepare({"provider": "ollama:local", "live": True, "text": "--no-tap"})
    assert args.text == "--no-tap" and args.live and not args.no_tap
    assert cfg.confirmations and not cfg.dry_run


def test_actions_use_mapped_coordinates():
    events = []
    ui = Desktop(events.append)
    cmd = Command("drag", {}, "")
    ui.action(ExecResult(cmd, [OSEvent("mouse_move", 12, 9), OSEvent("mouse_drag", -425.5, 0), OSEvent("sleep")]))
    assert events[-1]["point"] == [-425.5, 0]
    ui.action(ExecResult(cmd, [OSEvent("mouse_move", 23, 7)], error="blocked"))
    assert events[-1]["point"] is None
    ui.action(ExecResult(Command("type", {"text": "sensitive"}, "type sensitive")))
    assert "sensitive" not in str(events)
    assert not events[-1]["reply"]
    ui.action(ExecResult(Command("say", {"text": "请看这里"}, "")))
    assert events[-1]["reply"] and events[-1]["text"] == "请看这里"
    ui.action(ExecResult(Command("say", {"text": "no"}, ""), error="blocked"))
    assert not events[-1]["reply"]


def test_approval_is_one_use_and_expires():
    async def run():
        events = []
        ui = Desktop(events.append)
        request = asyncio.create_task(ui.ask("first"))
        await asyncio.sleep(0)
        token = events[-1]["id"]
        ui.receive({"id": token, "allow": True})
        assert await request
        other = asyncio.create_task(ui.ask("next", timeout=0.01))
        await asyncio.sleep(0)
        ui.receive({"id": token, "allow": True})
        assert not await other
        assert events[-1]["type"] == "dismiss"

    asyncio.run(run())


def test_guide_uses_captured_monitor_and_pixel_scale():
    args, cfg = prepare({"text": "在哪里", "guide": True, "provider": "ollama:vision"})
    assert args.guide and not args.live and cfg.dry_run
    events = []
    ui = Desktop(events.append)
    screen = DisplayGeometry(2, -1600, 200, 1600, 1200, 1)
    frame = Frame(b"", 800, 600, 0, display=screen)
    ui.action(ExecResult(Command("point_at", {"x": 400, "y": 0, "label": "菜单"}, "")), frame)
    assert events[-1]["point"] == [-799, 201] and events[-1]["text"] == "菜单"
    ui.action(ExecResult(Command("highlight", {"x": 50, "y": 0, "w": 100, "h": 50}, "")), frame)
    assert events[-1]["shape"] == "highlight"
    assert events[-1]["bounds"] == [-1600, 200, 1600, 1200]
    assert events[-1]["geometry"] == [101, 1, 200, 100]


def test_consent_preview_and_execution_agree_on_secondary_display():
    from freefall.act.events import HeldState, plan_events
    from freefall.act.mapping import Mapping

    events = []
    ui = Desktop(events.append)
    frame = Frame(b"", 800, 600, 0, display=DisplayGeometry(2, -1600, 200, 1600, 1200, 1))
    cmd = Command("click", {"x": 400, "y": 0}, "click 400 0")
    ui.preview(cmd, frame)
    ui.action(ExecResult(cmd, plan_events(cmd, Mapping.for_frame(frame), HeldState())), frame)
    assert [e["type"] for e in events] == ["target", "action"]
    assert events[0]["point"] == events[1]["point"] == [-799, 201]
    ui.preview(Command("type", {"text": "secret"}, ""), frame)
    assert len(events) == 2


@pytest.mark.skipif(sys.platform != "win32", reason="Windows anonymous pipe")
@pytest.mark.parametrize("control", ["deny", "stop", "disconnect"])
def test_pipe_shutdown_before_capture(control):
    async def check():
        events = []
        reader, writer = os.pipe()
        try:
            request = {"provider": "ollama:vision", "text": "请检查", "live": True}
            payload = json.dumps(request, ensure_ascii=False).encode() + b"\n"
            task = asyncio.create_task(session(Desktop(events.append), reader))
            os.write(writer, payload[:5])
            await asyncio.sleep(0.05)
            os.write(writer, payload[5:])
            while not events:
                await asyncio.sleep(0.01)
            assert events[0]["type"] == "confirm"
            if control == "disconnect":
                os.close(writer)
                writer = None
            else:
                reply = {"id": events[0]["id"], "allow": False} if control == "deny" else {"stop": True}
                os.write(writer, json.dumps(reply).encode() + b"\n")
            assert await task == 1
            assert events[-1]["type"] == "cancelled"
        finally:
            os.close(reader)
            if writer is not None:
                os.close(writer)

    asyncio.run(asyncio.wait_for(check(), 3))


@pytest.mark.parametrize("guide", [True, False])
def test_desktop_planner_obeys_mode_and_denial(monkeypatch, tmp_path, guide):
    from freefall.act.interrupt import UserInputMonitor
    from freefall.act.quartz import DryRunBackend
    from freefall.providers.fake import FakeProvider

    _fake_capture(monkeypatch)
    recorder = DryRunBackend()
    monkeypatch.setattr("freefall.act.backend.make_input_backend", lambda live: recorder)
    monkeypatch.setattr(UserInputMonitor, "start", lambda self: self)
    monkeypatch.setattr(UserInputMonitor, "stop", lambda self: None)
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    script = 'point 10 20 "Here"\ncircle 10 20 3\nclick 30 20\n' if guide else 'type "hello"\n'
    planner = FakeProvider(script=script + 'done "end"\n')
    monkeypatch.setattr("freefall.providers.get_provider", lambda *_: planner)
    events = []

    def respond(event):
        events.append(event)
        if event["type"] == "confirm":
            # Allow the session only. Reject every subsequent command prompt.
            ui.receive({"id": event["id"], "allow": len(events) == 1})

    ui = Desktop(respond)
    asyncio.run(ui.run({"provider": "ollama:vision", "text": "test", "guide": guide, "live": not guide}))
    assert not recorder.posted
    prompts = [e for e in events if e["type"] == "confirm"]
    if guide:
        assert not prompts
        assert any(e.get("shape") == "circle" for e in events)
        assert any(e.get("point") == [10.5, 20.5] for e in events)
        assert not any(e["type"] == "action" and e["text"] == "click" for e in events)
    else:
        assert len(prompts) == 2
        assert "hello" in prompts[1]["text"]


def test_persistent_desktop_host_reloads_env_and_isolates_requests(monkeypatch, tmp_path):
    from freefall.desktop import serve

    seen, events = [], []
    path = tmp_path / ".env"
    monkeypatch.delenv("FREEFALL_DESKTOP_KEY", raising=False)

    async def task(ui, request):
        seen.append((ui, os.getenv("FREEFALL_PROVIDER"), os.getenv("FREEFALL_DESKTOP_KEY")))
        os.environ["FREEFALL_DESKTOP_KEY"] = "one-turn-test"
        if request == 1:
            raise ValueError("first failed")
        return 0

    async def source():
        for seq in (1, 2):
            path.write_text(f"FREEFALL_PROVIDER=ollama:test{seq}", encoding="utf-8")
            yield dict(request=seq, seq=seq)
            while not events or events[-1].get("seq") != seq:
                await asyncio.sleep(0.01)

    monkeypatch.setattr(Desktop, "run", task)
    asyncio.run(asyncio.wait_for(serve(events.append, source(), path), 3))
    assert seen[0][0] is not seen[1][0]
    assert [s[1:] for s in seen] == [("ollama:test1", None), ("ollama:test2", None)]
    assert [e["code"] for e in events if e["type"] == "end"] == [1, 0]
    assert "FREEFALL_DESKTOP_KEY" not in os.environ


def test_host_ignores_old_consent_and_cancel_does_not_stop_the_next_session(tmp_path):
    from freefall.desktop import serve

    events = []

    async def source():
        for seq in (1, 2):
            yield dict(seq=seq, request=dict(provider="ollama:vision", text="任务", live=True))
            while not events or events[-1]["type"] != "confirm":
                await asyncio.sleep(0.01)
            if seq == 2:
                yield dict(seq=1, control=dict(id=events[-1]["id"], allow=True))
                yield dict(seq=1, control=dict(stop=True))
                await asyncio.sleep(0)
                assert events[-1]["type"] == "confirm"
            yield dict(seq=seq, control=dict(stop=True))
            while events[-1].get("seq") != seq:
                await asyncio.sleep(0.01)

    asyncio.run(asyncio.wait_for(serve(events.append, source(), tmp_path / ".env"), 3))
    assert [e["type"] for e in events] == ["confirm", "dismiss", "cancelled", "end"] * 2
