import asyncio
from types import SimpleNamespace

import pytest

from freefall.commands import Command, parse_line
from freefall.decide.local import LocalDecider
from freefall.desktop import prepare
from freefall.desktop_actions import DesktopGate


def request(**options):
    return dict(dict(provider="ollama:planner", text="work", background=True, uia=True,
                     window=dict(pid=1, hwnd=2, started=3, thread=4)), **options)


@pytest.mark.parametrize("bad", [
    dict(authorization=True), dict(authorization="auto"), dict(authorization="task", application_scope=True),
    dict(authorization="smart", uia=False), dict(authorization="smart", navigation=True),
    dict(authorization="task", background=False), dict(smart=True, decision_provider="fake:demo"),
    dict(smart=True, decision_provider=4), dict(smart=True, decision_provider="ollama:"),
    dict(microphone={"index": False, "name": "Mic"}), dict(microphone={"index": 0}),
])
def test_scope_validation(bad):
    with pytest.raises(ValueError):
        prepare(request(**bad))


def test_independent_decision_model():
    args, cfg = prepare(request(authorization="smart", smart=True, decision_provider="ollama:quick"))
    assert cfg.provider == "ollama:planner" and args.decision_provider == "ollama:quick"
    assert args.authorization == "smart" and cfg.risk_threshold > 0


@pytest.mark.parametrize("level,role,pattern,expected", [
    ("cautious", "AXTab", "select", "confirm"), ("smart", "AXTab", "select", "allow"),
    ("smart", "AXRow", "select", "confirm"), ("task", "AXRow", "select", "allow"),
    ("task", "AXDisclosureTriangle", "expand", "allow"), ("task", "AXButton", "invoke", "confirm"),
    ("task", "AXCheckBox", "toggle", "confirm"), ("task", "AXRadioButton", "select", "confirm"),
])
def test_scope_depends_on_capability(level, role, pattern, expected):
    async def run():
        gate = DesktopGate(LocalDecider(), live=True, authorization=level)
        base = dict(role=role, title="Reports", pattern=pattern, enabled=True, named=True)
        for update in [{}, dict(layer="popup"), dict(named=False), dict(enabled=False), dict(title="Delete account")]:
            cmd = Command("el_press", dict(el=1, element=dict(base, **update), table="t"), "press #1")
            assert (await gate.assess(cmd)).action == ("confirm" if update else expected)
            assert (await gate.assess(cmd, held=("control",))).action == "confirm"
        for line in ['type "text"', "press enter", "press delete", "press tab", "click 1 2"]:
            assert (await gate.assess(parse_line(line))).action == "confirm"
    asyncio.run(run())


def test_write_targets_are_explicit():
    from freefall.desktop_write import candidates
    base = dict(enabled=True, actions=["type"], title="正文", x=0, y=0, role="AXTextField")
    entries = {1: base, 2: dict(base, enabled=False), 3: dict(base, actions=[]),
               4: dict(base, edit="word"), 5: dict(base, actions=["type", "focus"])}
    assert list(candidates(entries)) == [1, 4, 5]
    assert not candidates({})


@pytest.mark.parametrize("text", [None, True, "  ", "abc\x00def", "x" * 2001])
def test_invalid_answer_never_enters_planner(text):
    from freefall.desktop import Desktop
    with pytest.raises(ValueError):
        asyncio.run(Desktop(lambda _: pytest.fail()).run({"write_answer": text}))


def test_device_reordered_or_removed():
    from freefall.audio.winmm import device_id, WAVE_MAPPER
    mic = {"index": 0, "name": "USB"}
    assert device_id(None, []) == WAVE_MAPPER
    assert device_id(mic, [mic]) == 0
    for devices in [[], [dict(mic, index=1)], [dict(mic, name="Other")]]:
        with pytest.raises(ValueError):
            device_id(mic, devices)


def test_live_uses_selected_device(monkeypatch):
    from freefall import desktop_live

    seen = []
    async def capture(device):
        seen.append(device)
        yield b"pcm"

    monkeypatch.setattr(desktop_live, "microphone", capture)
    events = []
    stream = SimpleNamespace(ui=SimpleNamespace(microphone={"index": 1, "name": "USB"}, send=events.append),
                             agent=SimpleNamespace(audio_q=asyncio.Queue(), feed_audio=seen.append))
    asyncio.run(desktop_live.Stream.audio(stream))
    assert seen == [stream.ui.microphone, b"pcm"]
    assert len(events) == 1 and events[0]["type"] == "level"
    assert set(events[0]) == {"type", "value"}


def test_local_voice_rejects_remote_endpoint():
    from freefall.desktop_voice import recognizer
    with pytest.raises(ValueError):
        recognizer(dict(engine="whisper", url="https://example.com/v1", language="zh", model="tiny"))


@pytest.mark.parametrize("engine", ["windows", "whisper", "local"])
def test_private_voice_capture(monkeypatch, engine):
    from freefall import desktop_voice as voice
    seen = []
    device = {"index": 1, "name": "USB"}
    finished = asyncio.Event()

    async def mic(selected):
        assert selected == device
        for _ in range(6):
            yield b"\x00\x40" * 1200
        finished.set()
        await asyncio.Event().wait()

    async def commands():
        await finished.wait()
        yield {"finish": True}

    async def transcribe(pcm, rate):
        assert rate == 24000 and pcm
        return "测试"

    loaded = []

    async def warm():
        loaded.append(True)

    monkeypatch.setattr(voice, "microphone", mic)
    stt = SimpleNamespace(transcribe=transcribe, timeout_s=1, warm=warm)
    monkeypatch.setattr(voice, "recognizer", lambda data: stt)
    args = dict(voice="listen", engine=engine, microphone=device)
    assert asyncio.run(voice.voice_session(SimpleNamespace(send=seen.append), args, commands())) == 0
    assert seen[-1]["type"] == "finished"
    assert len(loaded) == int(engine == "local")
    if engine == "windows":
        assert len([e for e in seen if e["type"] == "pcm"]) == 6
    else:
        assert [e["text"] for e in seen if e["type"] == "words"] == ["测试"]
        assert all("pcm" not in e for e in seen)


def test_tts_uses_only_openai_key(monkeypatch):
    from freefall import desktop_voice as voice
    from freefall.config import DEFAULT_BASE_URLS
    import httpx

    async def respond(request):
        assert str(request.url) == DEFAULT_BASE_URLS["openai"] + "/audio/speech"
        assert request.headers["Authorization"] == "Bearer speech-key"
        return httpx.Response(200, content=bytes(480))

    cfg = SimpleNamespace(api_key=lambda vendor: "speech-key" if vendor == "openai" else None,
                          base_url=lambda vendor: DEFAULT_BASE_URLS[vendor])
    monkeypatch.setattr(voice, "load_config", lambda: cfg)
    transport = httpx.MockTransport(respond)
    audio = asyncio.run(voice.synthesize(dict(text="test", speaker="nova", speed=1), transport=transport))
    assert audio.startswith(b"RIFF") and audio.endswith(bytes(480))


def test_live_waits_for_geometry_before_binding_controls():
    from freefall.desktop_live import Stream

    class Ring:
        frame = SimpleNamespace(seq=3, display="original", width=100, height=200)

        def newest(self):
            return self.frame

        async def wait_for(self, predicate, timeout):
            assert not predicate(self.frame)
            self.frame = SimpleNamespace(seq=4, display="resized", width=500, height=400)
            assert predicate(self.frame)
            return self.frame

    async def observe(*args):
        return args

    source = SimpleNamespace(target=SimpleNamespace(display="resized"))
    ui = SimpleNamespace(controls=SimpleNamespace(source=source, wait_for=observe))
    assert asyncio.run(Stream.table(SimpleNamespace(ui=ui, ring=Ring()))) == (4, 500, 400)



def test_offline_voice_cancel_never_flushes_partial_phrase(monkeypatch):
    from freefall import desktop_voice as voice

    started = asyncio.Event()
    closed = asyncio.Event()
    events = []

    async def microphone(device):
        try:
            yield bytes(2400)
            started.set()
            await asyncio.Event().wait()
        finally:
            closed.set()

    async def commands():
        await started.wait()
        yield {"stop": True}

    monkeypatch.setattr(voice, "microphone", microphone)
    args = dict(voice="listen", engine="whisper", language="zh-CN")
    assert asyncio.run(voice.voice_session(SimpleNamespace(send=events.append), args, commands())) == 1
    assert closed.is_set() and all(e["type"] == "level" for e in events)


def test_tts_will_not_reuse_compatible_endpoint(monkeypatch):
    from freefall import desktop_voice as voice

    cfg = SimpleNamespace(api_key=lambda vendor: "example", base_url=lambda vendor: "https://example.org/v1")
    monkeypatch.setattr(voice, "load_config", lambda: cfg)
    with pytest.raises(ValueError):
        asyncio.run(voice.synthesize(dict(text="test", speaker="nova", speed=1)))
