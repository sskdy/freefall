import pytest

from freefall.desktop import prepare
from freefall.desktop_center import brain_url, profile
from freefall.config import Config


@pytest.mark.parametrize("url", ["ws://example.org", "wss://u:p@example.org", "https://example.org", "wss://example.org/?key=x", "ws://localhost:bad"])
def test_bad_brain(url):
    with pytest.raises(ValueError):
        brain_url(url)


def test_profile(monkeypatch):
    vendor = "openai-compatible"
    monkeypatch.setenv("FREEFALL_OPENAI_COMPATIBLE_BASE_URL", "https://default.test")
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", "private")
    cfg = Config(provider=vendor + ":test")
    profile(cfg, {})
    assert cfg.api_key(vendor) == "private"
    profile(cfg, {"endpoint": "https://other.test/v1/"})
    assert cfg.base_url(vendor) == "https://other.test/v1"
    assert cfg.api_key(vendor) is None
    with pytest.raises(ValueError):
        profile(cfg, {"endpoint": "http://other.test"})


@pytest.mark.parametrize("policy,extra", [
    ({"drive": False}, {"live": True}),
    ({"window": True}, {}),
    ({"excluded": ["Private.exe"]}, {}),
    ({"voice": True}, {"realtime": True, "guide": True, "live_model": "openai:gpt-realtime"}),
    ({"strict": True}, {"live": True, "smart": True}),
    ({"drive": "false"}, {}),
])
def test_policy(policy, extra):
    with pytest.raises(ValueError, match="隐私"):
        prepare(dict(text="hello", provider="openai:test", policy=policy, **extra))


@pytest.mark.parametrize("guide", [False, True])
def test_real_brain_protocol(tmp_path, monkeypatch, guide):
    from brain_host import as_brain_host
    as_brain_host(monkeypatch, "windows")
    import asyncio
    from websockets.asyncio.server import serve
    from test_voice_local import _fake_capture
    from freefall.desktop import Desktop
    from freefall.desktop_remote import probe
    from freefall.server import Hub
    from freefall.act.quartz import DryRunBackend

    _fake_capture(monkeypatch)
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    recorder = DryRunBackend()
    monkeypatch.setattr("freefall.act.backend.make_input_backend", lambda live: recorder)
    events = []

    def respond(event):
        events.append(event)
        if event["type"] == "confirm":
            ui.receive({"id": event["id"], "allow": True})

    ui = Desktop(respond)

    async def check():
        cfg = Config(provider="fake:demo", data_dir=str(tmp_path))
        async with serve(Hub(cfg).websocket, "127.0.0.1", 0) as server:
            url = brain_url(f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}")
            assert await probe(url) == cfg.provider
            async with asyncio.timeout(15):
                assert await ui.run(dict(brain_url=url, text="Demo", provider="openai:test", guide=guide)) == 0
            assert events[-1]["status"] == "done"
            assert not recorder.posted
            assert any(e["type"] == "connected" for e in events)

    asyncio.run(check())


def test_decline_before_connect():
    import asyncio
    from freefall.desktop import Desktop

    events = []

    def deny(event):
        events.append(event)
        if event["type"] == "confirm":
            ui.receive({"id": event["id"], "allow": False})

    ui = Desktop(deny)
    assert asyncio.run(ui.run(dict(text="test", brain_url="wss://example.org"))) == 1
    assert events[-1]["type"] == "cancelled"


def test_private_windows(monkeypatch):
    from freefall.desktop_center import enforce

    monkeypatch.setattr("freefall.desktop_center.process_name", lambda w: w)
    data = dict(policy=dict(excluded=["Hidden.EXE"]))
    for windows in [["hidden.exe", "other.exe"], ["other.exe", "hidden.exe"]]:
        with pytest.raises(ValueError):
            enforce(data, windows)
    assert enforce(data, ["other.exe"]) == {"hidden.exe"}


def test_windows_native_cli(tmp_path, monkeypatch):
    import os
    if os.name != "nt":
        pytest.skip("Windows executable discovery")
    from freefall.providers import chatgpt

    shim = tmp_path / "codex.cmd"
    shim.touch()
    exe = tmp_path / "codex.exe"
    exe.touch()
    assert chatgpt.trusted_executable(shim) is None
    env = {"PATH": str(tmp_path), "OPENAI_API_KEY": "private"}
    assert "OPENAI_API_KEY" not in chatgpt.child_env(str(exe), env)
    monkeypatch.setattr("freefall.agent_windows.safe_owner", lambda path: path == exe)
    assert chatgpt.find_codex(env=env, home=tmp_path) is None
    monkeypatch.setattr("freefall.agent_windows.safe_owner", lambda path: True)
    assert chatgpt.find_codex(env=env, home=tmp_path) == str(exe)
