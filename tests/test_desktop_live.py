import asyncio

import pytest

from freefall.desktop import Desktop, prepare
from freefall.live.fake import FakeLiveBackend
from freefall.live.resolve import match_ax
from test_voice_local import _fake_capture

REQUEST = dict(provider="ollama:vision", text="", guide=True, realtime=True)


@pytest.mark.parametrize("name, query", [("字体设置", "字体设置"), ("Ｃａｆé", "café"), ("検索", "検索")])
def test_visible_control_names_in_user_language(name, query):
    candidates = [dict(title=value, role="AXButton") for value in ["取消", name]]
    assert match_ax(query, candidates)[0] == candidates[1]


def test_local_only_audio_setting_blocks_streaming(monkeypatch):
    monkeypatch.setenv("FREEFALL_STT", "whisper-local:small")
    events = []
    with pytest.raises(ValueError, match="麦克风"):
        asyncio.run(Desktop(events.append).run({**REQUEST, "live_model": "qwen:voice"}))
    assert not events


@pytest.mark.parametrize(
    "bad",
    [
        {"live": True},
        {"guide": False},
        {"background": True},
        {"realtime": 1},
        {"live_model": "openai-compatible:chat"},
        {"live_model": "fake:demo"},
    ],
)
def test_realtime_cannot_be_confused_with_control_or_demo(bad):
    with pytest.raises(ValueError):
        prepare({**REQUEST, **bad})


def test_consent_precedes_capture_and_audio():
    events = []

    def respond(event):
        events.append(event)
        if event["type"] == "confirm":
            ui.receive({"id": event["id"], "allow": False})

    ui = Desktop(respond)
    assert asyncio.run(ui.run(REQUEST)) == 1
    assert [e["type"] for e in events] == ["confirm", "dismiss", "cancelled"]


@pytest.fixture
def offline_live(monkeypatch, tmp_path):
    from freefall.act.interrupt import UserInputMonitor

    _fake_capture(monkeypatch)
    monkeypatch.setattr(UserInputMonitor, "start", lambda self: self)
    monkeypatch.setattr(UserInputMonitor, "stop", lambda self: None)
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))


def test_live_real_pumps_fake_audio_and_tools(offline_live, monkeypatch):
    backend = FakeLiveBackend(script=[[("act", {"lines": ["click 2 3"]}), ("draw", {"lines": ["circle 10 20 8"]})]])
    monkeypatch.setattr("freefall.live.make_backend", lambda *a, **kw: backend)
    events = []

    async def audio():
        yield b"\x00\x40" * 2400
        yield b"\0" * 24000
        while len(backend.results) < 2 or not backend.frames_sent:
            await asyncio.sleep(0.01)
        await backend.close()
        await asyncio.Event().wait()

    monkeypatch.setattr("freefall.desktop_live.microphone", audio)

    def respond(event):
        events.append(event)
        if event["type"] == "confirm":
            ui.receive({"id": event["id"], "allow": True})

    ui = Desktop(respond)
    asyncio.run(asyncio.wait_for(ui.run({**REQUEST, "live_model": "qwen:voice"}), 6))
    levels = [e["value"] for e in events if e["type"] == "level"]
    assert levels and 0 < levels[0] <= 100
    assert backend.frames_sent and any(e.get("shape") == "circle" for e in events)
    assert not dict(backend.results)["act"]["ok"]
    assert any(e.get("role") == "user" for e in events)
    assert not any(e.get("text") == "click" for e in events)


def test_local_live_multiple_turns(offline_live, monkeypatch):
    from freefall.providers.fake import FakeProvider

    planner = FakeProvider(script='answer "开设置"\ndone "end"\n')
    monkeypatch.setattr("freefall.providers.get_provider", lambda *_: planner)
    events = []

    def respond(event):
        events.append(event)
        if event["type"] == "confirm":
            ui.receive({"id": event["id"], "allow": True})
        if event["type"] == "listening":
            ui.receive({"utterance": "怎么改字号？"})
        if event["type"] == "turn":
            ui.receive({"utterance": "接下来呢？"} if len(planner.calls) == 1 else {"finish": True})

    ui = Desktop(respond)
    asyncio.run(asyncio.wait_for(ui.run({**REQUEST, "memory": True}), 6))
    assert len(planner.calls) == 2
    assert "怎么改字号" in planner.calls[1]["messages"][-1].content
    assert len([e for e in events if e.get("shape") == "answer"]) == 2


def test_winmm_buffers_are_released_when_stopped(monkeypatch):
    import ctypes
    from unittest.mock import Mock

    from freefall.audio import winmm

    mm = Mock()
    monkeypatch.setattr(ctypes, "WinDLL", lambda name: mm, raising=False)
    for op in ("waveInOpen", "waveInStart", "waveInPrepareHeader", "waveInAddBuffer"):
        getattr(mm, op).return_value = 0

    def fill(handle, ref, size):
        header = ctypes.cast(ref, ctypes.POINTER(winmm.Header)).contents
        header.flags = winmm.WHDR_DONE
        header.recorded = header.length
        return 0

    mm.waveInAddBuffer.side_effect = fill

    async def run():
        stream = winmm.microphone()
        data = await anext(stream)
        assert len(data) == winmm.RATE * winmm.BLOCK_MS // 1000 * 2
        await stream.aclose()

    asyncio.run(run())
    mm.waveInReset.assert_called_once()
    assert mm.waveInUnprepareHeader.call_count == winmm.BUFFERS
    mm.waveInClose.assert_called_once()


def test_realtime_audio_precedes_first_dashscope_image():
    from unittest.mock import AsyncMock

    from freefall.live.qwen import QwenOmniBackend
    from freefall.types import Frame

    async def check():
        backend = QwenOmniBackend(api_key="test")
        backend._send = AsyncMock()
        frame = asyncio.create_task(backend.send_frame(Frame(b"image", 1, 1, 0)))
        await asyncio.sleep(0)
        await backend.send_audio(b"\x00\x00", 16000)
        await frame
        assert [call.args[0]["type"] for call in backend._send.await_args_list] == [
            "input_audio_buffer.append",
            "input_image_buffer.append",
        ]

    asyncio.run(check())


WINDOW_LIVE = dict(
    provider="fake:demo", realtime=True, live_model="qwen:voice", background=True, uia=True,
    window=dict(hwnd=9001, pid=23, thread=18, started=987654321),
)


@pytest.mark.parametrize("bad", [
    {"window": None}, {"private": False}, {"live": True}, {"guide": True}, {"uia": False},
    {"uia": 1}, {"live_model": ""}, {"background": False},
])
def test_live_operations_require_one_explicit_window_and_stream(bad):
    with pytest.raises(ValueError):
        prepare({**WINDOW_LIVE, **bad})


def test_live_window_separate_consent(monkeypatch):
    monkeypatch.delenv("FREEFALL_STT", raising=False)
    prompts = []

    def respond(event):
        if event["type"] == "confirm":
            prompts.append(event["text"])
            ui.receive(dict(id=event["id"], allow=len(prompts) == 1))

    ui = Desktop(respond)
    assert asyncio.run(ui.run(WINDOW_LIVE)) == 1
    assert len(prompts) == 2 and all("qwen:voice" in p and "窗口" in p for p in prompts)


class InteractiveBackend(FakeLiveBackend):
    """One tool at a time, as a model waiting for each result would do."""

    def __init__(self):
        super().__init__()
        self.replies = asyncio.Queue()

    async def call(self, name, **args):
        from freefall.live.base import LiveEvent

        cid = str(len(self.results))
        await self.q.put(LiveEvent("tool_call", call_id=cid, name=name, args=args))
        return await self.replies.get()

    async def send_tool_result(self, call_id, name, result):
        await super().send_tool_result(call_id, name, result)
        self.replies.put_nowait(result)


@pytest.mark.parametrize("response", ["allow", "deny", "activity", "interrupted", "stale"])
def test_live_window_tools_through_real_gate(offline_live, monkeypatch, response):
    from types import SimpleNamespace

    from freefall.capture.backends import make_backend
    from freefall.desktop_live import PAGE_SIZE
    from freefall.live.base import LiveEvent
    from freefall.types import DisplayGeometry

    capture = make_backend()
    capture.target = SimpleNamespace(check=lambda: None, display=DisplayGeometry(1, 0, 0, 320, 200, 1))
    capture.close = lambda: None
    monkeypatch.setattr("freefall.window_session.bind", lambda target: capture.target)
    monkeypatch.setattr("freefall.capture.window_win.WindowCapture", lambda target: capture)
    backend = InteractiveBackend()
    monkeypatch.setattr("freefall.live.make_backend", lambda *a, **kw: backend)
    events, prompts, calls = [], [], []
    button = dict(n=1, x=10, y=10, w=40, h=25, role="AXButton", title="选择")
    edit = dict(button, n=3, x=150, role="AXTextField", title="名称", readable=True, actions=["type"], ancestor="列表")
    rows = [button, dict(button, n=2, x=80), edit, dict(button, n=4, enabled=False)]
    rows.extend(dict(button, n=n) for n in range(5, PAGE_SIZE + 3))
    value = '王 "小" 明\\test'

    def respond(event):
        events.append(event)
        if event["type"] == "confirm":
            if not event["action"]:
                ui.receive(dict(id=event["id"], allow=True))
            else:
                prompts.append(event)
                if response in {"activity", "interrupted"}:
                    backend.q.put_nowait(LiveEvent(response, active=True))
                else:
                    ui.receive(dict(id=event["id"], allow=response != "deny"))
        elif event["type"] == "uia":
            result = {"elements": rows}
            if event["op"] != "read":
                calls.append(event)
                result = {"error": "stale_target"} if response == "stale" else {"ok": True}
                if event["op"] == "read_text":
                    result["text"] = "Visible only"
            ui.receive(dict(id=event["id"], uia=result))

    async def audio():
        yield b"\0" * 2400
        call = backend.call
        assert "act" in backend.tools
        assert not (await call("find", offset=-1))["ok"]
        first = await call("find")
        controls = first["controls"]
        assert len(controls) == PAGE_SIZE and len({c["ref"] for c in controls}) == PAGE_SIZE
        last = await call("find", offset=first["next_offset"])
        assert len(last["controls"]) == 1 and "next_offset" not in last
        old = controls[0]["ref"]
        controls = (await call("find"))["controls"]
        ref = controls[1]["ref"]
        for invalid in [
            dict(lines=["click 20 20"]), dict(ref=old, operation="press"), dict(ref=None, operation="press"),
            dict(ref=ref, operation="press", text="unexpected"), dict(ref=ref, operation="type", text="a\npress #1"),
            dict(ref=ref, operation="read"), dict(ref=ref, operation="click"), dict(ref=ref, operation="type", text=""),
        ]:
            assert not (await call("act", **invalid))["ok"]
        assert not (await call("draw", lines=["press #2"]))["ok"]
        assert not prompts and not calls
        result = await call("act", operation="press", ref=ref)
        assert result["ok"] is (response == "allow")
        assert len(prompts) == 1 and "选择" in prompts[0]["text"] and "#2" in prompts[0]["text"]
        assert ui.pending is None
        ui.receive(dict(id=prompts[0]["id"], allow=True))
        assert not (await call("act", operation="press", ref=ref))["ok"]
        if response == "allow":
            ref = (await call("find"))["controls"][2]["ref"]
            result = await call("act", ref=ref, operation="type", text=value)
            assert result["ok"] and value not in str(result)
            assert "全部内容" in prompts[-1]["text"] and calls[-1]["text"] == value
        if response in {"allow", "deny"}:
            item = (await call("find"))["controls"][2]
            assert item["readable"] and item["ancestor"] == "列表"
            result = await call("act", ref=item["ref"], operation="read")
            assert "Live" in prompts[-1]["text"]
            assert result.get("visible") == ("Visible only" if response == "allow" else None)
            assert not (await call("act", ref=item["ref"], operation="read"))["ok"]
        await backend.close()
        await asyncio.Event().wait()

    monkeypatch.setattr("freefall.desktop_live.microphone", audio)
    ui = Desktop(respond)
    assert asyncio.run(asyncio.wait_for(ui.run(WINDOW_LIVE), 6)) == 0
    expected = {"allow": ["el_press", "el_type", "read_text"], "stale": ["el_press"]}
    assert [e["op"] for e in calls] == expected.get(response, [])
    for prompt, request in zip(prompts, calls):
        assert events.index(prompt) < events.index(request)


def test_live_reply_deduplication_resets_at_next_utterance():
    from types import SimpleNamespace

    from freefall.desktop_live import Stream

    async def check():
        events = []
        stream = SimpleNamespace(ui=Desktop(events.append), last_reply="")
        for _ in range(2):
            await Stream.emit(stream, "live.activity", who="user", active=True)
            await Stream.emit(stream, "say", text="完成了")
            await Stream.emit(stream, "live.transcript", role="agent", text="完成了", final=True)
            await Stream.emit(stream, "live.transcript", role="agent", text="请检查", final=True)
        assert [e["text"] for e in events if "text" in e] == ["完成了", "请检查"] * 2

    asyncio.run(check())


def test_live_audio_backpressure_stops_capture(offline_live, monkeypatch):
    from freefall.audio.winmm import BLOCK_MS, RATE

    backend = FakeLiveBackend()
    monkeypatch.setattr("freefall.live.make_backend", lambda *a, **kw: backend)
    closed = []

    async def audio():
        try:
            for _ in range(3000 // BLOCK_MS):
                yield b"\0\0" * (RATE * BLOCK_MS // 1000)
            pytest.fail("More than three seconds of unsent audio queued")
        finally:
            closed.append(True)

    monkeypatch.setattr("freefall.desktop_live.microphone", audio)

    def respond(event):
        if event["type"] == "confirm":
            ui.receive(dict(id=event["id"], allow=True))

    ui = Desktop(respond)
    with pytest.raises(RuntimeError, match="网络发送过慢"):
        asyncio.run(asyncio.wait_for(ui.run({**REQUEST, "live_model": "qwen:voice"}), 6))
    assert closed


SECOND = dict(WINDOW_LIVE["window"], hwnd=9002)


@pytest.mark.parametrize("partners", [None, "any", [None], [WINDOW_LIVE["window"]], [SECOND, SECOND],
                                      [dict(SECOND, hwnd=i) for i in range(1, 20)]])
def test_partner_windows_must_be_distinct_bounded_identities(partners):
    with pytest.raises(ValueError):
        prepare(dict(WINDOW_LIVE, partners=partners))


def test_partner_windows_only_in_live_background():
    with pytest.raises(ValueError):
        prepare(dict(WINDOW_LIVE, partners=[SECOND], guide=True, background=False))


@pytest.mark.parametrize("scenario", ["switch", "reject", "delegate", "stop", "deny", "unsafe", "repeat", "verify", "route", "cancel_route", "vision"])
def test_live_workspace(offline_live, monkeypatch, scenario):
    from types import SimpleNamespace

    from PIL import Image

    from freefall.providers.fake import FakeProvider
    from freefall.types import DisplayGeometry

    primary = WINDOW_LIVE["window"]["hwnd"]
    scenario_resumed = asyncio.Event()
    opened, actions, prompts, notices = [], [], [], []
    backend = InteractiveBackend()
    planner = FakeProvider(
        script='click 1 1\ndone "bad"\n' if scenario == "unsafe" else 'press #1\ntype #2 "hello"\ndone "ok"\n',
        first_token_s=10 if scenario == "stop" else 0,
    )
    if scenario in {"repeat", "verify"}:
        planner.scripts = ['type #2 "验证"\n', 'done "ok"\n' if scenario == "verify" else 'type #2 "验证"\n']

    if scenario in {"route", "cancel_route"}:
        planner.scripts = ['press #1\ndone "result-1"\n', 'type #2 "data"\ndone "ok"\n']

    class Capture:
        name = "window"

        def __init__(self, target):
            self.target = target
            self.closed = False
            opened.append(self)

        def grab(self, display, max_edge):
            assert self.target.display == display and not self.closed
            color = "blue" if actions and scenario in {"route", "cancel_route"} else "white"
            return Image.new("RGB", (320, 200), color)

        def close(self):
            self.closed = True

    def bind(identity):
        target = SimpleNamespace(
            display=DisplayGeometry(identity.hwnd, identity.hwnd - primary, 0, 320, 200, 1), check=lambda: None
        )
        target.refreshed = lambda: target
        return target

    monkeypatch.setattr("freefall.capture.window_win.WindowCapture", Capture)
    monkeypatch.setattr("freefall.window_session.bind", bind)
    monkeypatch.setattr("freefall.live.make_backend", lambda *a, **kw: backend)
    monkeypatch.setattr("freefall.providers.get_provider", lambda *a, **kw: planner)

    def respond(event):
        if event["type"] == "confirm":
            prompts.append(event)
            allowed = not (scenario == "reject" and len(prompts) > 2 or scenario == "deny" and event["action"]
                           or scenario == "cancel_route" and event.get("window") == 1 and not scenario_resumed.is_set())
            ui.receive(dict(id=event["id"], allow=allowed))
        elif event["type"] == "uia":
            if event["op"] == "read":
                item = dict(n=1, title="执行", role="AXButton", x=10, y=10, w=80, h=30, actions=["press"])
                result = dict(elements=[item, dict(item, n=2, title="值", role="AXTextField", y=50, actions=["type"])])
                assert event["bounds"][0] == ui.active_window - 1
            else:
                actions.append((ui.active_window, event["op"]))
                result = {"ok": True, "verified": event["op"] == "el_type"}
            ui.receive(dict(id=event["id"], uia=result))
        elif event["type"] == "job":
            notices.append(event["state"])

    async def audio():
        yield b"\0" * 2400
        call = backend.call
        assert "task" in backend.tools
        assert (await call("task", op="status"))["windows"] == 2
        assert not (await call("task", op="add", text=" "))["ok"]
        assert (await call("task", op="add", text="later"))["ok"]
        assert (await call("task", op="status"))["pending"][0]["text"] == "later"
        if scenario == "vision":
            planner.scripts = ['click 145 96\n', *planner.scripts]
            hit = await call("find", target="other")
            assert hit["point"] == [145, 96] and not hit["controls"] and not actions
        assert not (await call("find", target=None))["ok"]
        first = (await call("find", target="执行"))["controls"][0]
        assert first["actions"] == ["press"]
        assert not (await call("act", ref=first["ref"], operation="type", text="X"))["ok"]
        for index in (0, True, "2", 3):
            assert not (await call("task", op="switch", window=index))["ok"]
        result = await call("task", op="switch", window=2)
        if scenario == "reject":
            assert not result["ok"] and ui.active_window == 1 and len(opened) == 1
        else:
            assert result["ok"] and ui.active_window == 2 and opened[0].closed
            assert not (await call("act", ref=first["ref"], operation="press"))["ok"]
            if scenario == "switch":
                second = (await call("find"))["controls"][0]
                assert (await call("act", ref=second["ref"], operation="press"))["ok"]
                assert actions == [(2, "el_press")]
                rows = (await call("find"))["controls"]
                batch = [dict(ref=rows[0]["ref"], operation="press"),
                         dict(ref=rows[1]["ref"], operation="type", text="hello")]
                for bad in ([], batch * 7, [batch[0], batch[0]], batch + [dict(ref="stale", operation="press")]):
                    assert not (await call("act", steps=bad))["ok"]
                assert actions == [(2, "el_press")]
                assert (await call("act", steps=batch))["completed"] == 2
                assert actions[1:] == [(2, "el_press"), (2, "el_type")]
                assert not (await call("act", steps=batch))["ok"]
                assert (await call("task", op="switch", window=1))["ok"]
                assert ui.active_window == 1
            else:
                assert not (await call("task", op="delegate", text="   "))["ok"]
                kwargs = {}
                if scenario in {"route", "cancel_route"}:
                    for bad in ([], [None], [{"window": True, "text": "task"}],
                                [{"window": 3, "text": "task"}], [{"window": 1, "text": ""}]):
                        assert not (await call("task", op="delegate", steps=bad))["ok"]
                    kwargs["steps"] = [{"window": 2, "text": "first"}, {"window": 1, "text": "second"}]
                result = await call("task", op="delegate", text="执行后填写文字", **kwargs)
                assert result["ok"], result
                if scenario == "stop":
                    while not planner.calls:
                        await asyncio.sleep(0.01)
                    assert not (await call("task", op="switch", window=1))["ok"]
                    assert not (await call("task", op="delegate", text="again"))["ok"]
                    assert (await call("task", op="stop"))["ok"]
                while not notices or notices[-1] == "running":
                    await asyncio.sleep(0.01)
                status = await call("task", op="status")
                assert status["state"] == notices[-1] != "running"
                assert planner.calls and all(bool(c["images"]) == (scenario == "vision") for c in planner.calls)
                assert "执行" in planner.calls[1 if scenario == "vision" else 0]["messages"][-1].content
                assert "ollama:vision" in prompts[3]["text"]
                if scenario == "route":
                    assert actions == [(2, "el_press"), (1, "el_type")]
                    assert "result-1" in planner.calls[1]["messages"][-1].content
                    assert ui.active_window == 1 and status["state"] == "done"
                elif scenario == "cancel_route":
                    assert actions == [(2, "el_press")] and ui.active_window == 2
                    assert len(planner.calls) == 1 and status["state"] != "done"
                    assert status["resumable"] and status["completed"] == 1
                    assert not (await call("task", op="resume"))["ok"]
                    assert actions == [(2, "el_press")]
                    scenario_resumed.set()
                    count = len(notices)
                    ui.receive({"resume_job": True})
                    ui.receive({"resume_job": True})
                    while len(notices) == count or notices[-1] == "running":
                        await asyncio.sleep(0.01)
                    assert actions == [(2, "el_press"), (1, "el_type")]
                    assert (await call("task", op="status"))["state"] == "done"
                    assert not (await call("task", op="resume"))["ok"]
                elif scenario in {"delegate", "vision"}:
                    assert actions == [(2, "el_press"), (2, "el_type")]
                    assert sum(e["action"] for e in prompts) == 2
                elif scenario in {"repeat", "verify"}:
                    assert actions == [(2, "el_type")]
                    assert sum(e["action"] for e in prompts) == 1
                    assert "readback_verified" in planner.calls[1]["messages"][-1].content
                    assert "Screenshot:" not in planner.calls[0]["messages"][-1].content
                    assert (status["state"] == "done") == (scenario == "verify")
                    if scenario == "repeat":
                        assert status["needs_review"] and not status["resumable"]
                        assert not (await call("task", op="resume"))["ok"]
                else:
                    assert not actions and status["state"] != "done"
                assert (await call("find"))["ok"]
        await backend.close()
        await asyncio.Event().wait()

    monkeypatch.setattr("freefall.desktop_live.microphone", audio)
    ui = Desktop(respond)
    request = dict(WINDOW_LIVE, provider="ollama:vision", partners=[SECOND], vision=scenario == "vision")
    assert asyncio.run(asyncio.wait_for(ui.run(request), 9)) == 0
    assert all(c.closed for c in opened)

DRIVE = dict(provider="ollama:vision", realtime=True, live=True, live_drive=True, live_model="qwen:voice")


@pytest.mark.parametrize("override", [
    {"live": False}, {"guide": True}, {"window": SECOND}, {"background": True},
    {"live_model": ""}, {"live_drive": 1}, {"realtime": False, "live_model": ""},
    {"vision": "yes"}, {"vision": True, "provider": "fake:demo"},
])
def test_live_drive_is_an_explicit_separate_permission(override):
    with pytest.raises(ValueError):
        prepare({**DRIVE, **override})


@pytest.mark.parametrize("allow", [True, False])
def test_live_drive_real_gate_recorded_input(offline_live, monkeypatch, allow):
    from freefall.act.quartz import DryRunBackend
    from freefall.providers.fake import FakeProvider

    backend = InteractiveBackend()
    recorder = DryRunBackend()
    planner = FakeProvider(script='{"answers":[{"name":"check","probability":0.98}]}')
    monkeypatch.setattr("freefall.providers.get_provider", lambda *a: planner)
    monkeypatch.setattr("freefall.live.make_backend", lambda *a, **kw: backend)
    monkeypatch.setattr("freefall.act.backend.make_input_backend", lambda live: recorder)
    prompts = []

    def respond(event):
        if event["type"] == "confirm":
            prompts.append(event)
            ui.receive(dict(id=event["id"], allow=allow or not event["action"]))

    async def audio():
        yield b"\\0" * 2400
        call = backend.call
        for invalid in (["hold ctrl"], ["open folder"], ["click -1 0"], ["click 1 1", "open folder"], ["press a"] * 13):
            assert not (await call("act", lines=invalid))["ok"]
        assert not recorder.posted and len(prompts) == 2
        for line in ("press ctrl+a", "scroll 12 40 0 200", "drag 50 60 75 80", "click 50 50"):
            outcome = await call("act", lines=[line])
            assert outcome["ok"] is allow, outcome
        assert len([e for e in prompts if e["action"]]) == 4
        assert bool(recorder.posted) == allow
        batch = await call("act", lines=["press ctrl+a", 'type "draft"'])
        assert batch["ok"] is allow and batch["completed"] == (2 if allow else 0)
        assert sum(e["action"] for e in prompts) == (6 if allow else 5)
        check = await call("check", question="Is it complete?")
        assert check.get("answer") == "yes" and planner.calls[-1]["images"]
        await backend.close()
        await asyncio.Event().wait()

    monkeypatch.setattr("freefall.desktop_live.microphone", audio)
    ui = Desktop(respond)
    assert asyncio.run(asyncio.wait_for(ui.run(dict(DRIVE, vision=True)), 10)) == 0


def test_live_disconnect_then_reject_restoring_history(offline_live, monkeypatch, tmp_path):
    from freefall.desktop import serve

    backend = FakeLiveBackend()
    monkeypatch.setattr("freefall.live.make_backend", lambda *a, **kw: backend)
    captured = []

    async def mic():
        try:
            captured.append("opened")
            yield bytes(2400)
            raise ConnectionResetError()
        finally:
            captured.append("closed")

    monkeypatch.setattr("freefall.desktop_live.microphone", mic)
    request = dict(REQUEST, live_model="qwen:voice")
    events = []

    async def run():
        inbox = asyncio.Queue()
        await inbox.put(dict(seq=1, request=request))

        async def source():
            while (packet := await inbox.get()) is not None:
                yield packet

        seq = 1

        def send(event):
            nonlocal seq
            events.append(dict(event, seq=seq))
            if event["type"] == "confirm":
                inbox.put_nowait(dict(seq=seq, control=dict(id=event["id"], allow=seq == 1)))
            elif event["type"] == "end":
                if seq == 1:
                    seq = 2
                    inbox.put_nowait(dict(seq=2, request=dict(request, dialogue=[dict(role="user", text="hello")])))
                else:
                    inbox.put_nowait(None)

        await serve(send, source(), tmp_path / ".env")

    asyncio.run(asyncio.wait_for(run(), 10))
    assert captured == ["opened", "closed"]
    assert [e["recover"] for e in events if e["type"] == "error"] == ["network"]
    prompts = [e for e in events if e["type"] == "confirm"]
    assert len(prompts) == 2 and prompts[0]["id"] != prompts[1]["id"]
    assert "最近" in prompts[1]["text"]
    assert [e["type"] for e in events if e["seq"] == 2] == ["confirm", "dismiss", "cancelled", "end"]
