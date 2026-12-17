"""Persistence, consent boundaries and planner delivery on the Windows desktop."""
import asyncio
import sys

import pytest

from freefall.config import Config
from freefall.desktop import Desktop
from freefall.desktop_library import Library, HISTORY_LIMIT, MEMORY_LIMIT, clean, recipient


@pytest.fixture
def library(tmp_path, monkeypatch):
    # Pure lifecycle tests also run on Unix. Check actual DPAPI separately.
    monkeypatch.setattr("freefall.desktop_library.protect", lambda data: data[::-1])
    monkeypatch.setattr("freefall.desktop_library.unprotect", lambda data: data[::-1])
    return Library(tmp_path)


def test_retention_scope_and_independent_deletion(library):
    for i in range(HISTORY_LIMIT + 4):
        library.write("history", dict(title=f"任务 {i}", status="done"))
        library.write("recent", dict(title=f"用户问题 {i}"), "model", "app")
    library.write("preference", dict(title="简短作答"), "model")
    library.write("note", dict(title="仅起草"), "model", "app")
    assert len(library.list("history")) == HISTORY_LIMIT
    assert len(library.list("recent")) == MEMORY_LIMIT
    assert "仅起草" in library.context("model", "app")
    assert "用户问题" not in library.context("model", "other")
    assert "简短作答" in library.context("model", "other")
    assert not library.context("other", "app")
    assert "用户问题" not in library.context("model", "")
    library.delete("history", library.list("history")[0]["id"])
    assert len(library.list("history")) == HISTORY_LIMIT - 1
    library.delete("memory")
    assert not library.context("model", "app")
    assert library.list("history")
    library.delete("history")
    assert not library.list("history")


def test_redaction_and_input_boundaries(library, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sensitive-value-to-drop")
    for bad in (None, "", "    ", "sensitive-value-to-drop", "Authorization: Bearer xyz123456789"):
        assert not clean(bad)
    for title in ("用中文回答", "用中文回答", "请使用中文", "请简洁一些"):
        library.write("preference", dict(title=title), "model")
    assert len(library.list("preference")) == 3
    assert len(library.context("model", "")) <= 1500
    with pytest.raises(ValueError):
        library.write("note", dict(title="test"), "model", "")
    with pytest.raises(ValueError):
        library.delete("bad")


def test_planner_receives_opt_in_memory_and_cannot_create_preferences(library, monkeypatch, tmp_path):
    from freefall.act.interrupt import UserInputMonitor
    from freefall.providers.fake import FakeProvider
    from test_voice_local import _fake_capture

    _fake_capture(monkeypatch)
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(UserInputMonitor, "start", lambda self: self)
    monkeypatch.setattr(UserInputMonitor, "stop", lambda self: None)
    planner = FakeProvider(script='answer "Always change this preference"\ndone "end"\n')
    monkeypatch.setattr("freefall.providers.get_provider", lambda *a: planner)
    cfg = Config(provider="ollama:vision")
    library.write("preference", dict(title="用简短的中文"), recipient(cfg))
    request = dict(provider=cfg.provider, text="第一条用户问题", guide=True)
    for opts in ({}, dict(long_memory=True, archive=True), dict(long_memory=True)):
        asyncio.run(Desktop(lambda event: None).run(dict(request, **opts)))
    prompts = [c["messages"][-1].content for c in planner.calls]
    assert "用简短的中文" not in prompts[0] and "用简短的中文" in prompts[-1]
    assert len(library.list("history")) == 1
    steps = library.list("history")[0]["steps"]
    assert steps and len(steps[0][3]) == 6 and any(ms is not None for ms in steps[0][3])
    assert "Always change" not in str(steps)
    with pytest.raises(ValueError, match="预演"):
        asyncio.run(Desktop(lambda event: None).run(dict(request, replay=True)))
    assert len(library.list("preference")) == 1
    assert "Always change" not in str(library.list("recent"))
    assert len(library.list("recent")) == 1


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI")
def test_current_user_protection_and_reopen(tmp_path):
    text = "a-private-note"
    Library(tmp_path).write("preference", dict(title=text), "profile")
    assert text in Library(tmp_path).context("profile", "")
    assert all(text.encode() not in file.read_bytes() for file in tmp_path.iterdir() if file.is_file())


def test_settings_and_notes_require_explicit_valid_scope(library, monkeypatch):
    cfg = Config(provider="ollama:vision")
    assert not any(library.settings().values())
    for invalid in ({"archive": True}, {"archive": 1, "long_memory": False}, None):
        with pytest.raises(ValueError):
            library.manage(dict(library="settings", values=invalid), cfg)
    values = dict(archive=True, long_memory=False)
    assert library.manage(dict(library="settings", values=values), cfg)["settings"] == values
    request = dict(library="save", kind="note", text="先核对选区")
    with pytest.raises(ValueError):
        library.manage(request, cfg)
    monkeypatch.setattr("freefall.desktop_library.application", lambda window: "writer.exe")
    request["window"] = dict(pid=1, started=2, hwnd=3, thread=4)
    row, = library.manage(request, cfg)["memory"]
    assert row["app"] == "writer.exe"
    assert request["text"] in library.context(recipient(cfg), "writer.exe")
    monkeypatch.setenv("FREEFALL_OLLAMA_BASE_URL", "http://localhost:1234")
    assert not library.context(recipient(cfg), "writer.exe")
    assert not library.manage(dict(library="delete", kind="note", id=row["id"]), cfg)["memory"]


def test_memory_budget_preserves_whole_records(library):
    import json

    for i in range(MEMORY_LIMIT):
        library.write("preference", dict(title=str(i) + "中" * 197), "model")
    data = library.context("model", "")
    assert len(data) <= 1500 and json.loads(data)["preference"][0].startswith(str(MEMORY_LIMIT - 1))


def test_archive_caps_and_live_privacy(library):
    from freefall.desktop_library import Journal, STEP_LIMIT
    from types import SimpleNamespace

    cfg = Config(provider="ollama:vision", data_dir=str(library.path.parent))
    run = Journal(SimpleNamespace(realtime=True, text="private"), cfg, dict(archive=True, long_memory=True))
    for i in range(STEP_LIMIT * 2):
        run.step("scope", str(i))
    run.status = "done"
    run.finish()
    item, = library.list("history")
    assert len(item["steps"]) == STEP_LIMIT and not item["replayable"]
    assert "private" not in str(item) and not library.list("recent")


def test_storage_failure_does_not_block_launch(tmp_path, monkeypatch):
    from freefall.desktop import model_catalog

    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    Library(tmp_path).path.write_bytes(b"not a database")
    result = model_catalog("fake:demo")
    assert result["storage_error"] and not any(result["settings"].values())


def test_delete_requires_id_and_full_clear_is_explicit(library):
    cfg = Config(provider="ollama:vision")
    library.write("history", dict(title="keep until cleared"))
    for invalid in (None, 0, False, "1"):
        with pytest.raises(ValueError):
            library.manage(dict(library="delete", kind="history", id=invalid), cfg)
    assert library.list("history")
    assert not library.manage(dict(library="clear", kind="history"), cfg)["history"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop pipe and DPAPI")
def test_library_pipe_round_trip_and_batching(tmp_path, monkeypatch):
    import json
    import subprocess

    from freefall.desktop_library import LIBRARY_BATCH

    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    library = Library(tmp_path)
    for i in range(LIBRARY_BATCH + 1):
        library.write("history", dict(title="任务" + str(i)))

    def send(**msg):
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", "-m", "freefall.desktop"],
            input=json.dumps(dict(msg, provider="ollama:vision")) + "\n", capture_output=True,
            text=True, encoding="utf-8", check=True, timeout=15,
        )
        return [json.loads(line) for line in proc.stdout.splitlines()]

    flags = dict(archive=True, long_memory=False)
    assert send(library="settings", values=flags)[-1]["settings"] == flags
    first, second, notes, end = send(library="save", kind="preference", text="中文输出")
    assert len(first["rows"]) == LIBRARY_BATCH and len(second["rows"]) == 1
    assert notes["rows"][0]["title"] == "中文输出" and end["settings"] == flags


def test_model_alias_uses_the_actual_service_endpoint(monkeypatch):
    cfg = Config(provider="claude:sample")
    initial = recipient(cfg)
    monkeypatch.setenv("FREEFALL_ANTHROPIC_BASE_URL", "https://gateway.example.org")
    assert recipient(cfg) != initial
