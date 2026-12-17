import asyncio
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from freefall.capture.gate import encode_jpeg
from freefall.desktop import prepare
from freefall.types import Frame
from test_desktop_live import WINDOW_LIVE, InteractiveBackend, offline_live  # noqa: F401


def workspace(**opts):
    return {**WINDOW_LIVE, "partners": [dict(WINDOW_LIVE["window"], hwnd=9002)], **opts}


@pytest.mark.parametrize("data", [
    dict(WINDOW_LIVE, overview=True), workspace(overview=1), workspace(native_voice="yes"),
    dict(provider="ollama:test", text="hello", native_voice=True), workspace(authorization="all"),
    workspace(authorization="smart", application_scope=True),
])
def test_permissions_fail_closed(data):
    with pytest.raises(ValueError):
        prepare(data)


def test_explicit_workspace_capabilities():
    args, cfg = prepare(workspace(overview=True, native_voice=True, authorization="task"))
    assert args.overview and args.native_voice and cfg.risk_threshold > 0
    args, cfg = prepare(workspace())
    assert not args.overview and not args.native_voice and cfg.risk_threshold == 0


def test_output_lifetime_and_flush():
    from freefall.audio.winmm import Player, WHDR_DONE

    calls = []
    class Device:
        def __getattr__(self, name):
            def call(*args):
                calls.append(name)
                return 0
            return call

    with Player(Device()) as player:
        player.write(bytes(2400))
        assert len(player.pending) == 1
        player.pending[0][0].flags |= WHDR_DONE
        player.write(bytes(1200))
        assert len(player.pending) == 1
        player.flush()
        assert not player.pending
        with pytest.raises(ValueError):
            player.write(b"x")
        with pytest.raises(RuntimeError):
            player.write(bytes(player.limit + 2))
    assert calls.count("waveOutUnprepareHeader") == calls.count("waveOutWrite") == 2
    assert calls.index("waveOutReset") < calls.index("waveOutClose")


def test_native_stream_interrupt_and_resume(offline_live, monkeypatch):
    from freefall import desktop_live
    from freefall.desktop import Desktop
    from freefall.live import LiveEvent

    backend = InteractiveBackend()
    player = Mock()
    events = []
    def create(*args, **kwargs):
        assert kwargs["speak"] is True
        return backend

    async def audio():
        yield bytes(2400)
        for ev in (LiveEvent("audio_out", audio=b"AB"), LiveEvent("activity", active=True),
                   LiveEvent("audio_out", audio=b"CD"), LiveEvent("activity", active=False),
                   LiveEvent("audio_out", audio=b"EF")):
            await backend.q.put(ev)
        await backend.close()
        await asyncio.Event().wait()

    def receive(event):
        events.append(event)
        if event["type"] == "confirm":
            ui.receive(dict(id=event["id"], allow=True))

    monkeypatch.setattr("freefall.live.make_backend", create)
    monkeypatch.setattr(desktop_live, "Player", lambda: player)
    monkeypatch.setattr(desktop_live, "microphone", audio)
    ui = Desktop(receive)
    assert asyncio.run(ui.run(dict(guide=True, realtime=True, live_model="qwen:voice", native_voice=True))) == 0
    assert [c.args[0] for c in player.write.call_args_list] == [b"AB", b"EF"]
    player.flush.assert_called()
    player.close.assert_called_once()
    assert any(e.get("native_voice") for e in events)


def test_workspace_composition_keeps_active_coordinates():
    from freefall.desktop_workspace import compose

    frame = Frame(encode_jpeg(Image.new("RGB", (320, 200), "red")), 320, 200, 1)
    result = compose(frame, 2, [(1, Image.new("RGB", (240, 200), "blue"))])
    assert result.width > frame.width and result.height >= frame.height
    image = Image.open(BytesIO(result.jpeg))
    assert image.getpixel((310, 180))[0] > 220
    assert image.getpixel((result.width - 120, result.height // 2))[2] > 220
    assert frame.width == 320 and frame.height == 200


def test_checkpoint_requires_local_review_and_never_replays():
    from freefall.desktop_jobs import Jobs

    async def run():
        ui = SimpleNamespace(ask=AsyncMock(side_effect=[False, True]), send=Mock(), active_window=1)
        stream = SimpleNamespace(ui=ui, session=SimpleNamespace(job=None), closing=True)
        jobs = Jobs(stream, None, {"killswitch": SimpleNamespace(stopped=False)})
        jobs.plan = (dict(window=1, text="write"), dict(window=2, text="check"))
        jobs.stage, jobs.total, jobs.uncertain, jobs.state = 1, 2, True, "stopped"
        jobs._launch = Mock(return_value={"ok": True})
        assert not (await jobs.resume())["ok"]
        await jobs.review()
        assert not jobs.previous and jobs.uncertain
        await jobs.review()
        assert len(jobs.previous) == 1 and jobs.resumable
        assert not jobs.uncertain
        await jobs.review()
        assert len(jobs.previous) == 1
        jobs._launch.assert_not_called()
    asyncio.run(run())



@pytest.mark.parametrize("effect,approved,changed,expected", [
    ("whole", True, False, False), ("range", False, False, False),
    ("caret", True, True, False), ("range", True, False, True),
])
def test_insert_scope_cannot_expand_or_outlive_authorization(effect, approved, changed, expected):
    from freefall.desktop_write import place_text

    table = SimpleNamespace(table="scope", get=lambda n: dict(actions=["type"]))
    ui = SimpleNamespace(automation=AsyncMock(side_effect=[dict(effect=effect), dict(ok=True, verified=True)]),
                         ask=AsyncMock(return_value=approved))
    def valid():
        return not (changed and ui.ask.await_count)

    result = asyncio.run(place_text(ui, SimpleNamespace(check=Mock()), table, 1, "target", "草稿",
                                    current=valid, selection_only=True))
    assert result["ok"] == expected
    assert ui.automation.await_count == (2 if expected else 1)
    if expected:
        assert ui.automation.await_args.kwargs == dict(op="commit_write", text="草稿", anchor="scope:1")


@pytest.mark.parametrize("issued,failed,expected", [(False, True, 2), (True, True, 1), (False, False, 1)])
def test_transport_recovery_only_before_dispatch(monkeypatch, issued, failed, expected):
    from freefall.desktop_jobs import ControlPlanner
    from freefall.desktop_actions import DesktopBrain

    brain = object.__new__(ControlPlanner)
    brain.dispatched = issued
    brain.timings = []
    brain.elements = Mock()
    brain.print = Mock()
    brain._model_failed = failed
    brain.killswitch = SimpleNamespace(stopped=False)
    brain.interrupted = asyncio.Event()
    attempt = AsyncMock(side_effect=[ConnectionResetError(), (1, False)])
    monkeypatch.setattr(DesktopBrain, "_turn", attempt)
    if expected == 2:
        assert asyncio.run(brain._turn(1)) == (1, False)
        brain.elements.clear.assert_called_once()
    else:
        with pytest.raises(ConnectionResetError):
            asyncio.run(brain._turn(1))
    assert attempt.await_count == expected



def test_partner_change_refreshes_static_main_and_releases_helpers(monkeypatch):
    from freefall import desktop_workspace as workspace

    closed = []
    colors = iter(["blue", "blue", "green"])
    class Capture:
        def __init__(self, target):
            self.target = target

        def grab_current(self, edge):
            return Image.new("RGB", (edge, 180), next(colors)), None

        def close(self):
            closed.append(self.target)

    monkeypatch.setattr(workspace, "WindowCapture", Capture)
    targets = [SimpleNamespace(refreshed=lambda i=i: i) for i in (1, 2)]
    overview = workspace.Workspace(targets)
    frame = Frame(encode_jpeg(Image.new("RGB", (320, 200), "red")), 320, 200, 1)
    first, before = overview.snapshot(frame, 1, None, True)
    same, _ = overview.snapshot(frame, 1, before, False)
    changed, _ = overview.snapshot(frame, 1, before, False)
    assert same is None and changed.jpeg != first.jpeg
    overview.close()
    assert closed == [2]


def test_native_qwen_discards_late_audio_from_interrupted_response():
    from freefall.live.qwen import QwenOmniBackend

    async def wire():
        yield dict(type="response.created", response=dict(id="first"))
        yield dict(type="response.audio.delta", response_id="first", delta="QUI=")
        yield dict(type="input_audio_buffer.speech_started")
        yield dict(type="input_audio_buffer.speech_stopped")
        yield dict(type="response.audio.delta", response_id="first", delta="Q0Q=")
        yield dict(type="response.created", response=dict(id="second"))
        yield dict(type="response.audio.delta", response_id="second", delta="RUY=")

    async def run():
        backend = QwenOmniBackend(api_key="dummy", speak=True)
        assert "audio" in backend.session_update("test", [])["session"]["modalities"]
        backend._wire_events = wire
        return [event.audio async for event in backend.events() if event.kind == "audio_out"]

    assert asyncio.run(run()) == [b"AB", b"EF"]



def test_visual_navigation_failure_reverts_to_confirmation(monkeypatch):
    from brain_host import as_brain_host
    from freefall.commands import Command
    from freefall.decide.local import LocalDecider
    from freefall.desktop_actions import DesktopGate

    as_brain_host(monkeypatch, "windows")
    gate = DesktopGate(LocalDecider(), authorization="task", live=True)
    visual = SimpleNamespace(name="vision", decide=AsyncMock(side_effect=TimeoutError))
    gate.verify_navigation_with(visual)
    el = dict(role="AXRow", title="Reports", pattern="select", enabled=True, named=True)
    cmd = Command("el_press", dict(el=1, element=el, table="t"), "press #1")
    frame = Frame(b"image", 1, 1, 1)
    assert asyncio.run(gate.assess(cmd, frame)).action == "confirm"
    assert visual.decide.await_args.kwargs["images"] == [frame]
    visual.decide.reset_mock()
    el.update(role="AXButton", pattern="invoke")
    assert asyncio.run(gate.assess(cmd, frame)).action == "confirm"
    visual.decide.assert_not_awaited()
