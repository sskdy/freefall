"""Exercise the desktop entry point as well as individual contracts."""
import asyncio
import sys
from io import BytesIO

import pytest
from PIL import Image

from freefall.commands import parse_line
from freefall.desktop import Desktop, prepare
from freefall.desktop_actions import DesktopGate, LocalRequests, SystemActions, resolve_target
from freefall.types import Frame


@pytest.fixture
def offline(monkeypatch, tmp_path):
    from freefall.act.interrupt import UserInputMonitor
    from test_voice_local import _fake_capture

    _fake_capture(monkeypatch)
    monkeypatch.setattr("freefall.capture.displays.cursor_position", lambda: (20, 20))
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(UserInputMonitor, "start", lambda self: self)
    monkeypatch.setattr(UserInputMonitor, "stop", lambda self: None)
    monkeypatch.setattr("freefall.providers.get_provider", lambda *args: pytest.fail("unexpected provider call"))
    monkeypatch.setattr("freefall.desktop.use_key", lambda *args, **kwargs: pytest.fail("unexpected key access"))


@pytest.mark.parametrize("text", ["scroll down", "Please zoom in", "press ctrl+a", "copy 0 0 50 50", "open example.org"])
def test_preview_without_provider_or_key(offline, text):
    events = []
    assert asyncio.run(Desktop(events.append).run(dict(text=text, provider="openai:unused"))) == 0
    assert events[-1]["status"] == "done" and "预演" in events[-1]["text"]
    assert not any(event["type"] == "confirm" for event in events)


@pytest.mark.parametrize("text", ["type a reply to Anna", "scroll down and press enter", "press ctrl+a\ntype hi"])
def test_local_only_never_falls_back_to_model(offline, text):
    with pytest.raises(ValueError, match="本地"):
        asyncio.run(Desktop(lambda _: None).run(dict(text=text, local_only=True)))


def test_repeat_is_short_lived_and_scoped():
    requests = LocalRequests()
    requests.record(("a",), 10, 0, 120)
    assert requests.match("again", ("a",), 11).dy == 120
    assert requests.match("again", ("b",), 11) is None
    assert requests.match("again", ("a",), 30) is None
    assert requests.match("reload", ("a",), 11, app="chrome.exe")
    assert requests.match("reload", ("a",), 11, app="editor.exe") is None


@pytest.mark.parametrize("name", ["file:///C:/test", "javascript:alert(1)", "https://a@b.com",
                                  "mailto:a@b.com?attach=test", "../file", r"\\host\share", "a.exe /c x", ""])
def test_open_rejects_untrusted_targets(name):
    with pytest.raises(ValueError):
        resolve_target(name, lambda _: None)


def test_open_valid_targets_and_scope():
    assert resolve_target("example.org/help", lambda _: None) == ("link", "https://example.org/help")
    assert resolve_target("My Editor", lambda _: ("app", "installed")) == ("app", "installed")
    with pytest.raises(ValueError):
        SystemActions(private=True).resolve("https://example.org")


def test_copy_is_clipped_and_only_on_confirmation(monkeypatch):
    buf = BytesIO()
    Image.new("RGB", (60, 50), "red").save(buf, format="JPEG")
    frame = Frame(buf.getvalue(), 60, 50, 0)
    writes = []
    monkeypatch.setattr("freefall.desktop_actions.write_picture", lambda data: writes.append(data))
    cmd = parse_line("copy 20 10 80 15")
    actions = SystemActions(private=True)
    actions.execute(cmd, frame, live=False)
    assert not writes
    actions.execute(cmd, frame, live=True)
    assert Image.open(BytesIO(writes[0])).size == (40, 15)


@pytest.mark.parametrize("flag", ["local_only", "smart", "navigation"])
def test_desktop_policy_requires_boolean(flag):
    with pytest.raises(ValueError):
        prepare(dict(text="test", **{flag: "yes"}))


def test_only_explicitly_approved_navigation_can_skip_a_prompt():
    from freefall.commands import Command
    from freefall.decide.local import LocalDecider

    async def check():
        gate = DesktopGate(LocalDecider(), live=True, navigation=True)
        for role, operation, label, expected in [
            ("AXTab", "select", "Reports", "allow"), ("AXTab", "select", "Delete account", "confirm"),
            ("AXButton", "invoke", "Reports", "confirm"), ("AXTab", "invoke", "Reports", "confirm"),
            ("AXTab", "select", "", "confirm"),
        ]:
            el = dict(role=role, title=label, pattern=operation, enabled=True, named=True)
            cmd = Command("el_press", dict(el=1, element=el, table="t"), "press #1")
            assert (await gate.assess(cmd)).action == expected
        for line in ['open "example.org"', "copy 1 1 10 10", 'type "hello"', "press enter"]:
            assert (await gate.assess(parse_line(line))).action == "confirm"

    asyncio.run(check())


def test_relative_tabs_require_unambiguous_stable_choices():
    from freefall.desktop_actions import relative_tab

    tab = dict(role="AXTab", enabled=True, actions=["press"], selected=False)
    rows = {9: tab, 6: dict(tab, selected=True), 4: tab}
    assert relative_tab(rows, 1) == 4
    assert relative_tab(rows, -1) == 9
    groups = {n: dict(item, container=3) for n, item in rows.items()}
    groups[1] = dict(tab, selected=True, container=7)
    assert relative_tab(groups, 1) == 4
    with pytest.raises(ValueError):
        relative_tab({**groups, 2: dict(tab, container=7)}, 1)
    with pytest.raises(ValueError):
        relative_tab({**rows, 8: dict(tab, selected=True)}, 1)
    with pytest.raises(ValueError):
        relative_tab({9: tab}, -1)


def test_stale_plan_drops_queued_lines_then_reobserves(offline, monkeypatch):
    from types import SimpleNamespace
    from freefall.capture.backends import make_backend
    from freefall.providers.fake import FakeProvider
    from freefall.types import DisplayGeometry

    capture = make_backend()
    capture.target = SimpleNamespace(check=lambda: None, display=DisplayGeometry(1, 0, 0, 320, 200, 1))
    capture.close = lambda: None
    monkeypatch.setattr("freefall.window_session.bind", lambda target: capture.target)
    monkeypatch.setattr("freefall.capture.window_win.WindowCapture", lambda target: capture)
    monkeypatch.setattr("freefall.desktop_automation.PROVIDER_SETTLE_S", 0)
    monkeypatch.setattr("freefall.desktop.use_key", lambda *a, **kw: None)
    planner = FakeProvider(script='press #1\npress #2\ndone "finished"\n')
    monkeypatch.setattr("freefall.providers.get_provider", lambda *_: planner)
    events = []

    def respond(event):
        if event["type"] == "confirm":
            ui.receive(dict(id=event["id"], allow=True))
        if event["type"] == "uia":
            events.append(event)
            if event["op"] == "read":
                row = dict(n=1, role="AXButton", title="Choice", x=1, y=2, w=12, h=8)
                response = {"elements": [row, dict(row, n=2, x=18)]}
            else:
                response = {"error": "stale_target"}
            ui.receive(dict(id=event["id"], uia=response))

    ui = Desktop(respond)
    window = dict(pid=10, hwnd=4, started=5, thread=1)
    asyncio.run(ui.run(dict(text="choose item", provider="ollama:any", background=True, uia=True, window=window)))
    calls = [e["anchor"] for e in events if e["op"] == "el_press"]
    assert 2 <= len(calls) <= 3 and len(set(calls)) == len(calls)
    assert all(key.endswith(":1") for key in calls)


def test_equivalent_app_names_require_a_unique_local_target():
    from freefall.desktop_catalog import choose

    entries = [("My Editor", "app", "a"), ("Other", "app", "b")]
    assert choose(entries, "MY editor") == ("app", "a")
    assert choose(entries[::-1], "editor") is None
    assert choose(entries + [("my editor", "app", "a")], "My Editor") == ("app", "a")
    with pytest.raises(ValueError):
        choose(entries + [("my editor", "app", "b")], "My Editor")


@pytest.mark.parametrize("approve", [False, True])
def test_real_local_dispatch_waits_for_approval(offline, monkeypatch, approve):
    from freefall.act.quartz import DryRunBackend

    monkeypatch.setattr("freefall.act.backend.make_input_backend", lambda live: DryRunBackend())
    writes = []
    prompts = []
    monkeypatch.setattr("freefall.desktop_actions.write_picture", lambda data: writes.append(data))

    def event(e):
        if e["type"] == "confirm":
            prompts.append(e)
            ui.receive(dict(id=e["id"], allow=not e["action"] or approve))

    ui = Desktop(event)
    code = asyncio.run(ui.run(dict(text="copy 10 10 32 24", live=True, local_only=True)))
    assert [e["action"] for e in prompts] == [False, True]
    assert (code == 0) == approve and len(writes) == int(approve)


@pytest.mark.parametrize("decision", ["", "ollama:quick"])
def test_smart_completion_uses_selected_verifier(offline, monkeypatch, decision):
    from freefall.act.quartz import DryRunBackend
    from freefall.providers.fake import FakeProvider

    monkeypatch.setattr("freefall.act.backend.make_input_backend", lambda live: DryRunBackend())
    monkeypatch.setattr("freefall.desktop.use_key", lambda *a, **kw: None)
    provider = FakeProvider(script='done "ready"\n')
    verifier = FakeProvider(script='{"answers":[{"name":"step_done","probability":0.98}]}')
    providers = iter([provider, verifier])
    requests = []

    def resolve(spec, config):
        requests.append(spec)
        return next(providers)

    monkeypatch.setattr("freefall.providers.get_provider", resolve)
    events = []

    def event(e):
        events.append(e)
        if e["type"] == "confirm":
            ui.receive(dict(id=e["id"], allow=True))

    ui = Desktop(event)
    code = asyncio.run(ui.run(dict(text="verify the page", provider="ollama:vision", live=True, smart=True,
                                   decision_provider=decision)))
    assert requests == ["ollama:vision", decision or "ollama:vision"]
    assert any((decision or "ollama:vision") in e["text"] for e in events if e["type"] == "confirm")
    assert code == 0 and events[-1]["status"] == "done"
    assert provider.calls and verifier.calls and verifier.calls[-1]["images"] == 1


def test_navigation_timeout_requires_confirmation():
    from freefall.commands import Command

    class FailedDecider:
        name = "failed"

        async def decide(self, *args, **kwargs):
            raise TimeoutError

    gate = DesktopGate(FailedDecider(), live=True, navigation=True)
    el = dict(role="AXTab", title="Reports", pattern="select", enabled=True, named=True)
    cmd = Command("el_press", dict(el=1, element=el, table="t"), "press #1")
    assert asyncio.run(gate.assess(cmd)).action == "confirm"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows clipboard adapter")
def test_windows_clipboard_conversion_with_isolated_sink(monkeypatch):
    import win32clipboard
    import win32con
    import win32gui

    from freefall.desktop_actions import write_picture

    sink = []
    monkeypatch.setattr(win32clipboard, "OpenClipboard", lambda owner: sink.append(win32gui.IsWindow(owner)))
    monkeypatch.setattr(win32clipboard, "EmptyClipboard", lambda: sink.append("emptied"))
    monkeypatch.setattr(win32clipboard, "SetClipboardData", lambda fmt, data: sink.append((fmt, data)))
    monkeypatch.setattr(win32clipboard, "CloseClipboard", lambda: sink.append("closed"))
    buf = BytesIO()
    Image.new("RGB", (12, 16), "red").save(buf, format="PNG")
    write_picture(buf.getvalue())
    assert sink[0] and sink[1] == "emptied" and sink[-1] == "closed"
    fmt, contents = sink[2]
    assert fmt == win32con.CF_DIB
    with Image.open(BytesIO(contents)) as image:
        assert image.size == (12, 16) and image.getpixel((0, 0)) == (255, 0, 0)


def test_open_binds_one_exact_target_without_shell_interpolation(monkeypatch):
    opened = []
    monkeypatch.setattr("os.startfile", opened.append, raising=False)
    actions = SystemActions(private=False)
    first = parse_line('open "https://example.org/path?x=abc&y=def"')
    second = parse_line('open "https://example.net/"')
    assert "example.org" in actions.describe(first)
    with pytest.raises(ValueError):
        actions.execute(second, None, True)
    assert not opened
    actions.describe(first)
    actions.execute(first, None, True)
    with pytest.raises(ValueError):
        actions.execute(first, None, True)
    assert opened == [first.args["text"]]


def test_smart_checks_do_not_fan_out():
    from freefall.desktop_actions import DesktopDecider

    class Counter:
        name = "test"
        active = 0
        peak = 0

        async def decide(self, questions):
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(0)
            self.active -= 1
            return questions

    async def check():
        counter = Counter()
        bounded = DesktopDecider(counter)
        result = await asyncio.gather(*(bounded.decide(i) for i in range(20)))
        assert result == list(range(20)) and counter.peak == 1

    asyncio.run(check())


def test_navigation_preserves_uia_safety_metadata(monkeypatch):
    from freefall.desktop_automation import Controls
    from freefall.decide.local import LocalDecider
    from freefall.types import DisplayGeometry

    async def run():
        async def read(**kwargs):
            item = dict(n=1, role="AXTab", title="Notes", pattern="select", actions=["press"],
                        enabled=True, named=True, x=2, y=1, w=20, h=20)
            return {"elements": [item, dict(item, n=2, layer="dialog"), dict(item, n=3, named=False)]}

        monkeypatch.setattr("freefall.desktop_automation.PROVIDER_SETTLE_S", 0)
        table = await Controls(read, DisplayGeometry(1, 0, 0, 320, 200, 1)).wait_for(1, 320, 200)
        gate = DesktopGate(LocalDecider(), live=True, navigation=True)
        for n, expected in [(1, "allow"), (2, "confirm"), (3, "confirm")]:
            cmd = parse_line(f"press #{n}", elements=table)
            assert (await gate.assess(cmd)).action == expected

    asyncio.run(run())


def test_stop_precedes_atomic_gesture():
    from types import SimpleNamespace
    from freefall.act.executor import Executor
    from freefall.clock import SessionClock

    backend = SimpleNamespace(special=lambda *_: pytest.fail("gesture after stop"))
    executor = Executor(backend, SessionClock(), live=True)
    executor.killswitch.trigger("stop")
    result = asyncio.run(executor.execute(parse_line("press ctrl+a"), None))
    assert result.error and not result.injected


@pytest.mark.parametrize("intent, expected", [
    ("press ctrl+a", ["focus #7", "press control+a"]),
    ('type "hello"', ["focus #7", 'type "hello"']),
    ("next tab", ["press #2"]),
])
def test_background_local_plans_must_resolve_a_single_target(intent, expected):
    from freefall.desktop_actions import background_plan

    request = LocalRequests().match(intent, None, 0)
    edit = dict(role="AXTextField", enabled=True, actions=["type", "focus"])
    tab = dict(role="AXTab", enabled=True, actions=["press"], container=3, selected=True)
    elements = {7: edit, 1: tab, 2: dict(tab, selected=False)}
    assert background_plan(request, elements, 320, 200) == expected
    with pytest.raises(ValueError):
        background_plan(request, {}, 320, 200)
    if request.kind == "type":
        with pytest.raises(ValueError):
            background_plan(request, {7: edit, 8: edit}, 320, 200)
        with pytest.raises(ValueError):
            background_plan(request, {7: dict(edit, enabled=False)}, 320, 200)
        with pytest.raises(ValueError):
            background_plan(request, {7: dict(edit, actions=["type"])}, 320, 200)


def test_local_preview_does_not_depend_on_model_selector(offline):
    ui = Desktop(lambda _: None)
    assert asyncio.run(ui.run(dict(text="next tab", provider="", local_only=True))) == 0


def test_background_edit_prefer_unique_native_focus():
    from freefall.desktop_actions import background_plan

    intent = LocalRequests().match("press ctrl+shift+left", None, 0)
    field = dict(enabled=True, actions=["focus", "type"])
    rows = {4: dict(field, focused=True), 5: field, 6: dict(field, enabled=False, focused=True)}
    assert background_plan(intent, rows, 160, 120)[0] == "focus #4"
    with pytest.raises(ValueError):
        background_plan(intent, {**rows, 5: rows[4]}, 160, 120)
    with pytest.raises(ValueError):
        background_plan(intent, {4: field, 5: dict(enabled=True, focused=True, actions=["type"])}, 160, 120)



def test_decision_provider_does_not_inherit_planner_vault_key(tmp_path, monkeypatch):
    import freefall.desktop as desktop

    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))

    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", "shared-provider-key")
    monkeypatch.setenv("FREEFALL_DESKTOP_KEY", "")

    async def run(args, cfg, *, desktop):
        assert cfg.api_key("openai-compatible") == "planner-only"
        assert desktop.decision_config.api_key("openai-compatible") == "shared-provider-key"
        return 0

    def handle(event):
        if event["type"] == "confirm":
            ui.receive(dict(id=event["id"], allow=True))

    ui = desktop.Desktop(handle)
    monkeypatch.setattr(desktop, "_run_async", run)
    assert asyncio.run(ui.run(dict(text="verify the page", provider="openai-compatible:vision", live=True,
                                   smart=True, decision_provider="openai-compatible:fast", key="planner-only"))) == 0
