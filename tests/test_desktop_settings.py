import asyncio
import hashlib

import httpx
import pytest

from freefall.audio import local_speech as local
from freefall.desktop import prepare
from freefall.desktop_voice import recognizer, voice_session


@pytest.mark.parametrize("bad", [-1, None, True, 1.5, "2", 10000])
def test_invalid_motion_tolerance(bad):
    with pytest.raises(ValueError, match="接管"):
        prepare(dict(text="test", provider="fake:demo", motion_tolerance=bad))


def test_motion_tolerance_keeps_accumulated_movement():
    from freefall.act.interrupt import MotionFilter

    assert prepare(dict(text="a", provider="fake:demo"))[0].motion_tolerance == 0
    motion = MotionFilter(4)
    assert motion.accept(-100, 20, True)  # Self events reach the existing tag filter.
    assert not motion.accept(-98, 21, False)
    assert not motion.accept(-97, 21, False)
    assert motion.accept(-96, 23, False)
    assert MotionFilter(0).accept(1, 1, False)


@pytest.fixture
def speech(monkeypatch, tmp_path):
    spec = "test:mini"
    block = b"abc"
    files = {"weights": ("remote", len(block), hashlib.sha256(block).hexdigest())}
    monkeypatch.setitem(local.MODELS, spec, local.LocalModel("mini", "repo", "rev", files, "type", "int8"))
    monkeypatch.setenv("FREEFALL_MODELS_DIR", str(tmp_path))
    monkeypatch.setattr(local, "runtime_available", lambda: True)
    monkeypatch.setattr(local, "python_supported", lambda: True)
    install = local.install

    def download(name, progress):
        with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=block))) as client:
            install(name, progress, http=client)

    monkeypatch.setattr(local, "install", download)
    return spec


def manage(op, spec):
    class Events:
        messages = []

        def send(self, event):
            self.messages.append(event)

    async def source():
        await asyncio.Event().wait()
        yield None

    assert asyncio.run(voice_session(Events(), dict(voice=op, model=spec), source())) == 0
    return Events.messages


def test_speech_lifecycle(speech):
    entries = manage("catalog", None)[-1]["models"]
    assert {m["spec"] for m in entries} == set(local.MODELS)
    events = manage("install", speech)
    assert any(m.get("percent") == 100 for m in events)
    assert local.installed(speech)
    stt = recognizer(dict(engine="local", model=speech, language="zh-CN"))
    assert isinstance(stt, local.LocalTranscription) and stt.language_hint == "zh"
    manage("verify", speech)
    folder = local.model_dir(speech)
    (folder / "weights").write_bytes(b"bad")
    with pytest.raises(local.LocalSpeechError):
        manage("verify", speech)
    (folder / "mine").touch()
    manage("remove", speech)
    assert not local.installed(speech) and (folder / "mine").exists()


@pytest.mark.parametrize("spec", ["", "../x", None, []])
def test_speech_rejects_unknown_model(spec):
    with pytest.raises(ValueError):
        manage("remove", spec)
    with pytest.raises(ValueError):
        recognizer(dict(engine="local", model=spec))


def test_cancel_model_install(speech, monkeypatch):
    class Ui:
        def send(self, event):
            pass

    async def cancel():
        yield {"cancel": True}

    def install(name, progress):
        import time
        for _ in range(100):
            time.sleep(.005)
            progress(.1)
        pytest.fail("ignored cancel")

    monkeypatch.setattr(local, "install", install)
    assert asyncio.run(voice_session(Ui(), dict(voice="install", model=speech), cancel())) == 1
    assert not local.installed(speech)


def test_local_speech_does_not_route_to_remote_when_runtime_missing(speech, monkeypatch):
    monkeypatch.setattr(local, "runtime_available", lambda: False)
    assert not manage("catalog", None)[-1]["ready"]
    with pytest.raises(ValueError, match="Windows"):
        recognizer(dict(engine="local", model=speech, url="https://example.com"))


def test_low_disk_stops_before_download(speech, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr("freefall.desktop_speech.shutil.disk_usage", lambda path: SimpleNamespace(free=0))
    with pytest.raises(local.LocalSpeechError, match="空间"):
        manage("install", speech)
    assert not local.installed(speech)


def test_connection_test_uses_no_capture_or_task(monkeypatch):
    from types import SimpleNamespace
    from freefall import desktop, cli

    async def ping(spec, cfg):
        assert spec == cfg.provider == "fake:offline"
        return True, "ok"

    async def messages(fd):
        yield {"ping": "fake:offline"}

    events = []
    monkeypatch.setattr(cli, "_ping", ping)
    monkeypatch.setattr(desktop, "messages", messages)
    assert asyncio.run(desktop.session(SimpleNamespace(send=events.append), None)) == 0
    assert events == [dict(type="ping", ok=True, text="ok")]
