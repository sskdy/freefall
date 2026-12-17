import asyncio
from types import SimpleNamespace

import pytest
from PIL import Image

from freefall.desktop import prepare


@pytest.mark.parametrize("extra", [{"live": True}, {"guide": True, "realtime": True, "live_model": "qwen:voice"}])
def test_remote_has_local_gate(extra):
    args, cfg = prepare(dict(provider="openai:test", text="go", brain_url="wss://brain.test", **extra))
    assert cfg.confirmations and args.brain_url.endswith("/v1/session")
    assert not args.smart


def test_remote_per_action_only():
    with pytest.raises(ValueError):
        prepare(dict(text="x", provider="openai:m", live=True, smart=True, brain_url="wss://brain.test"))


def test_mask_negative_origin_and_scale():
    from freefall.desktop_scope import redact_frame

    image = Image.new("RGB", (100, 50), "white")
    display = SimpleNamespace(x=-200, y=20, width_pt=200, height_pt=100)
    redact_frame(image, display, [(-180, 30, -150, 50), (-20, 100, 20, 180)])
    assert image.getpixel((12, 7)) == image.getpixel((99, 49)) == (0, 0, 0)
    assert image.getpixel((60, 20)) == (255, 255, 255)


def test_scope_change_fails_closed():
    from freefall.desktop_scope import FilteredCapture

    backend = SimpleNamespace(grab=lambda *_: Image.new("RGB", (5, 5)))
    snapshots = iter([((0, 0, 3, 3),), ()])
    capture = FilteredCapture(backend, lambda: next(snapshots))
    with pytest.raises(RuntimeError):
        capture.grab(SimpleNamespace(width_pt=5, height_pt=5), 5)


def test_memory_transfer_decline(monkeypatch):
    from freefall.desktop import Desktop

    events = []
    def respond(event):
        events.append(event)
        if event["type"] == "confirm":
            ui.receive({"id": event["id"], "allow": False})

    ui = Desktop(respond)
    result = asyncio.run(ui.run(dict(text="next", provider="ollama:m",
                                     transfer=[dict(role="user", text="earlier")])))
    assert result == 1 and "earlier" in events[0]["text"]


def test_remote_rejects_old_or_unapproved_input():
    from freefall.desktop_remote import dispatch

    msg = dict(cmd_id="a", mode="drive", frame_seq=1, line="click 4 4")
    frame = SimpleNamespace(width=100, height=100, jpeg=b"new")
    brain = SimpleNamespace(ring=SimpleNamespace(newest=lambda: frame))
    ui = SimpleNamespace(controls=None)
    assert not asyncio.run(dispatch(msg, "drive", brain, ui, {}, set()))
    with pytest.raises(ValueError):
        asyncio.run(dispatch(msg, "guide", brain, ui, {}, set()))


@pytest.fixture
def remote_env(monkeypatch, tmp_path):
    from brain_host import as_brain_host
    from test_voice_local import _fake_capture
    from freefall.act.interrupt import UserInputMonitor
    from freefall.act.quartz import DryRunBackend

    as_brain_host(monkeypatch, "windows")
    _fake_capture(monkeypatch)
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(UserInputMonitor, "start", lambda self: self)
    monkeypatch.setattr(UserInputMonitor, "stop", lambda self: None)
    recorder = DryRunBackend()
    monkeypatch.setattr("freefall.act.backend.make_input_backend", lambda live: recorder)
    return recorder


@pytest.mark.parametrize("approve", [True, False, None])
def test_remote_input_needs_local_confirmation(remote_env, approve):
    import json
    from websockets.asyncio.server import serve
    from freefall.desktop import Desktop
    from freefall.desktop_remote import send

    events = []
    prompt = asyncio.Event()

    def respond(event):
        events.append(event)
        if event["type"] == "confirm":
            if event["action"] and approve is None:
                prompt.set()
                return
            ui.receive({"id": event["id"], "allow": approve or not event["action"]})

    ui = Desktop(respond)
    replies = []

    async def socket(ws):
        request = json.loads(await ws.recv())
        assert request["data"]["mode"] == "drive"
        await send(ws, "session.created", provider="test")
        assert isinstance(await ws.recv(), bytes)
        assert json.loads(await ws.recv())["type"] == "input.text.append"
        await send(ws, "computer.commands", cmds=[dict(cmd_id="a", line="click 15 15", mode="drive", frame_seq=1)])
        if approve is None:
            await asyncio.wait_for(prompt.wait(), 3)
            await ws.close()
            return
        async for raw in ws:
            if isinstance(raw, str):
                replies.extend(json.loads(raw)["data"]["results"])
                if approve:
                    await send(ws, "task.updated", origin="user", state="done")
                return

    async def check():
        async with serve(socket, "127.0.0.1", 0) as server:
            url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            await ui.run(dict(text="click", provider="ollama:m", live=True, brain_url=url))
    asyncio.run(asyncio.wait_for(check(), 10))
    assert any(e.get("action") for e in events if e["type"] == "confirm")
    assert ui.pending is None
    assert replies == ([] if approve is None else [{"cmd_id": "a", "ok": approve}])
    assert bool(remote_env.posted) == bool(approve)


def test_remote_live_with_memory(remote_env, monkeypatch, tmp_path):
    from websockets.asyncio.server import serve
    from freefall.config import Config
    from freefall.desktop import Desktop
    from freefall.server import Hub
    from freefall.live.fake import FakeLiveBackend

    backend = FakeLiveBackend(script=[[("say", {"text": "ok"})]])
    monkeypatch.setattr("freefall.live.make_backend", lambda *a, **kw: backend)
    monkeypatch.setattr("freefall.server.session.voice_stays_local", lambda cfg: False)

    async def audio():
        yield b"\x00\x40" * 2400
        yield b"\0" * 24000
        await asyncio.Event().wait()

    monkeypatch.setattr("freefall.desktop_remote.microphone", audio)
    events = []

    def respond(event):
        events.append(event)
        if event["type"] == "confirm":
            ui.receive({"id": event["id"], "allow": True})
    ui = Desktop(respond)

    async def check():
        async with serve(Hub(Config(provider="fake:demo", data_dir=str(tmp_path))).websocket, "127.0.0.1", 0) as server:
            url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            task = asyncio.create_task(ui.run(dict(text="", provider="ollama:m", brain_url=url,
                        guide=True, realtime=True, live_model="qwen:voice", transfer=[dict(role="user", text="prior")])))
            try:
                while not task.done() and not (backend.frames_sent and backend.results):
                    await asyncio.sleep(.02)
                if task.done():
                    await task
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    asyncio.run(asyncio.wait_for(check(), 10))
    assert "prior" in backend.system and backend.frames_sent and backend.results
    assert any(e["type"] == "level" for e in events)
    assert not remote_env.posted


def test_local_live_uses_only_confirmed_memory(remote_env, monkeypatch, tmp_path):
    from freefall.config import Config
    from freefall.desktop import Desktop
    from freefall.desktop_library import Library, recipient
    from freefall.live.fake import FakeLiveBackend

    monkeypatch.setattr("freefall.desktop_library.protect", lambda x: x)
    monkeypatch.setattr("freefall.desktop_library.unprotect", lambda x: x)
    library = Library(tmp_path)
    cfg = Config(provider="ollama:vision")
    library.write("preference", {"title": "short answers"}, recipient(cfg))
    library.write("preference", {"title": "wrong account"}, recipient(Config(provider="ollama:other")))
    backend = FakeLiveBackend(script=[])
    monkeypatch.setattr("freefall.live.make_backend", lambda *a, **kw: backend)

    async def audio():
        yield bytes(3200)
        await backend.close()
        await asyncio.Event().wait()

    monkeypatch.setattr("freefall.desktop_live.microphone", audio)

    async def run(allow):
        def respond(event):
            if event["type"] == "confirm":
                ui.receive({"id": event["id"], "allow": allow or "short answers" not in event["text"]})
        ui = Desktop(respond)
        await ui.run(dict(text="", provider=cfg.provider, long_memory=True, guide=True,
                          realtime=True, live_model="qwen:voice"))

    asyncio.run(asyncio.wait_for(run(False), 5))
    assert not backend.system
    asyncio.run(asyncio.wait_for(run(True), 5))
    assert "short answers" in backend.system and "wrong account" not in backend.system


@pytest.mark.parametrize("override", [dict(live=True), dict(policy=dict(window=True)), dict(screen_index=-1)])
def test_mask_cannot_override_scope(override):
    data = dict(text="x", provider="ollama:m", mask=True, policy=dict(excluded=["private.exe"]))
    with pytest.raises(ValueError):
        prepare(dict(data, **override))


def test_transfer_history_is_bounded():
    from freefall.desktop import Desktop
    data = dict(text="question", provider="ollama:m", transfer=[dict(role="user", text="past")] * 7)
    with pytest.raises(ValueError):
        asyncio.run(Desktop(lambda e: None).run(data))


@pytest.mark.parametrize("network_timeout", [True, False])
def test_remote_deadline_is_not_a_network_failure(monkeypatch, network_timeout):
    from contextlib import asynccontextmanager
    from freefall import desktop_remote

    @asynccontextmanager
    async def connect(*args, **kwargs):
        if network_timeout:
            raise TimeoutError("connection")
        await asyncio.Event().wait()
        yield None

    monkeypatch.setattr(desktop_remote, "connection", connect)
    args = SimpleNamespace(draw=False, draw_visible=False, brain_url="", window=None)
    ui = SimpleNamespace(session=SimpleNamespace(mode="guide"))
    run = desktop_remote.run(args, None, None, 1 if network_timeout else 0, ui)
    if network_timeout:
        with pytest.raises(TimeoutError, match="connection"):
            asyncio.run(run)
    else:
        assert asyncio.run(run).status == "timeout"


def test_remote_live_interrupt_revokes_pending_prompt(remote_env, monkeypatch):
    import json
    from websockets.asyncio.server import serve
    from freefall.desktop import Desktop
    from freefall.desktop_remote import send

    async def silence():
        await asyncio.Event().wait()
        yield b""

    monkeypatch.setattr("freefall.desktop_remote.microphone", silence)
    prompt = asyncio.Event()
    replies = []

    def respond(event):
        if event["type"] == "confirm":
            if event["action"]:
                prompt.set()
            else:
                ui.receive({"id": event["id"], "allow": True})

    ui = Desktop(respond)

    async def socket(ws):
        await ws.recv()
        await send(ws, "session.created", provider="test")
        await ws.recv()
        assert json.loads(await ws.recv())["type"] == "live.start"
        await send(ws, "live.state", on=True)
        await send(ws, "live.transcript", role="user", final=True, text="click")
        await send(ws, "computer.commands", cmds=[dict(cmd_id="a", line="click 15 15", mode="drive", frame_seq=1)])
        await asyncio.wait_for(prompt.wait(), 4)
        await send(ws, "live.activity", who="user", active=True)
        async for raw in ws:
            if isinstance(raw, str):
                replies.extend(json.loads(raw)["data"]["results"])
                await send(ws, "error")
                return

    async def check():
        async with serve(socket, "127.0.0.1", 0) as server:
            url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            await ui.run(dict(text="", provider="ollama:m", brain_url=url, live=True,
                              realtime=True, live_drive=True, live_model="qwen:voice"))

    asyncio.run(asyncio.wait_for(check(), 10))
    assert replies == [{"cmd_id": "a", "ok": False}]
    assert not remote_env.posted and ui.pending is None
