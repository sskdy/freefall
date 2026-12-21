"""The scope is an OS identity, never a title or a foreground fallback."""

import asyncio
import json
import os
import subprocess
import sys
import threading
from contextlib import contextmanager
from dataclasses import asdict, replace
from queue import Queue

import pytest

from freefall.act.events import OSEvent
from freefall.act.executor import Executor
from freefall.clock import SessionClock
from freefall.commands import Command
from freefall.desktop import prepare
from freefall.types import Frame
from freefall.window_session import BackgroundInput, WindowId, WindowTarget

IDENTITY = {"hwnd": 9001, "pid": 23, "thread": 18, "started": 987654321}
REQUEST = {"provider": "ollama:vision", "text": "请填写", "window": IDENTITY, "background": True}
desktop_only = pytest.mark.skipif(
    sys.platform != "win32" or os.getenv("FREEFALL_WINDOWS_E2E") != "1",
    reason="requires an interactive Windows desktop and FREEFALL_WINDOWS_E2E=1",
)


@pytest.mark.parametrize(
    "overrides",
    [
        {"window": None},
        {"window": None, "private": True, "background": False},
        {"private": False},
        {"window": {}},
        {"window": {**IDENTITY, "pid": False}},
        {"window": {**IDENTITY, "hwnd": 0}},
        {"window": {**IDENTITY, "started": "987654321"}},
        {"background": "true"},
        {"guide": True},
        {"live": True},
        {"provider": "fake:demo"},
        {"background": False, "live": True},
    ],
)
def test_scope_and_mode_must_be_unambiguous(overrides):
    with pytest.raises(ValueError):
        prepare({**REQUEST, **overrides})


def test_background_is_live_only_inside_one_window():
    args, cfg = prepare(REQUEST)
    assert args.live and args.background and cfg.confirmations and not cfg.dry_run
    assert args.window == WindowId(**IDENTITY)
    args, cfg = prepare({**REQUEST, "background": False, "guide": True})
    assert not args.live and args.guide and cfg.dry_run


@pytest.mark.parametrize("change", ["started", "thread", "pid", "hwnd", "bounds"])
def test_window_replacement_or_movement_invalidates_target(change):
    identity = WindowId(**IDENTITY)
    bounds = (-1200, 10, -200, 610)
    target = WindowTarget(identity, bounds)
    target.verify(identity, bounds)
    assert target.display.width_pt == 1000 and target.display.x == -1200
    with pytest.raises(RuntimeError):
        if change == "bounds":
            target.verify(identity, (-1199, 10, -199, 610))
        else:
            target.verify(replace(identity, **{change: IDENTITY[change] + 1}), bounds)


def test_unsupported_batch_posts_nothing():
    backend = BackgroundInput(None)
    recorded = []
    backend.post = recorded.append
    executor = Executor(backend, SessionClock(), live=True)
    result = asyncio.run(executor.execute(Command("press", {"keys": ["control", "a"]}, "press control+a"), None))
    assert result.error and not recorded
    frame = Frame(b"", 200, 100, 0)
    double = Command("double", {"x": 10, "y": 10}, "double 10 10")
    result = asyncio.run(executor.execute(double, frame))
    assert result.error and not recorded
    with pytest.raises(ValueError):
        backend.validate([OSEvent("mouse_move", 0, 0), OSEvent("mouse_down"), OSEvent("mouse_drag")])


@desktop_only
def test_window_frame_is_private_even_when_covered():
    import win32con as c
    import win32gui as gui

    from freefall.capture.window_win import WindowCapture
    from freefall.window_session import bind

    with fixture_windows() as (target, cover, edit, button):
        bound = bind(target)
        capture = WindowCapture(bound)
        try:
            frame = capture.grab(bound.display, 640)
            assert frame.getpixel((25, 25)) == (255, 255, 255)
            assert bound.identity.hwnd != cover
            assert gui.WindowFromPoint((int(bound.display.x) + 25, int(bound.display.y) + 25)) == cover
            backend = BackgroundInput(bound)
            x, y = bound.display.x + 30, bound.display.y + 70
            foreground = gui.GetForegroundWindow()
            backend.post(OSEvent("mouse_down", x, y))
            backend.post(OSEvent("mouse_up", x, y))
            backend.post(OSEvent("unicode", text="测试 123"))
            # Synchronize with the fixture's own message loop.
            for _ in range(50):
                if gui.GetWindowText(edit) == "测试 123":
                    break
                threading.Event().wait(0.01)
            assert gui.GetWindowText(edit) == "测试 123"
            assert gui.GetWindowText(cover) == "cover"
            assert gui.GetForegroundWindow() == foreground
            for kind in ["mouse_down", "mouse_up"]:
                backend.post(OSEvent(kind, x, bound.display.y + 110))
            for _ in range(50):
                if gui.SendMessage(button, c.BM_GETCHECK, 0, 0):
                    break
                threading.Event().wait(0.01)
            assert gui.SendMessage(button, c.BM_GETCHECK, 0, 0)
            assert gui.GetForegroundWindow() == foreground
            with pytest.raises(RuntimeError):
                backend.post(OSEvent("unicode", text="no selected text field"))
            with pytest.raises(RuntimeError):
                backend.post(OSEvent("mouse_down", bound.display.x - 1, y))
            gui.ShowWindow(target.hwnd, 0)
            with pytest.raises(RuntimeError):
                capture.grab(bound.display, 640)
        finally:
            capture.close()


@contextmanager
def fixture_windows(*, modal=False, focus=False, framed=False, black=False):
    import win32con as c
    import win32gui as gui

    from freefall._win32 import ensure_dpi_aware
    from freefall.window_session import identity

    ensure_dpi_aware()
    ready = Queue()
    stop = threading.Event()

    def run():
        windows = []
        bitmap = None
        try:
            for name, style in [("target", c.SS_WHITERECT), ("cover", c.SS_BLACKRECT)]:
                if black and name == "cover":
                    style = c.SS_BITMAP
                border = c.WS_CAPTION | c.WS_THICKFRAME if framed and name == "target" else 0
                h = gui.CreateWindowEx(
                    c.WS_EX_TOOLWINDOW, "STATIC", name, c.WS_POPUP | border | style, 40, 40, 280, 150, 0, 0, 0, None
                )
                windows.append(h)
                if style == c.SS_BITMAP:
                    # SS_BLACKRECT may use a grey theme brush. Supply actual zero pixels.
                    import ctypes

                    create = ctypes.WinDLL("gdi32").CreateBitmap
                    create.restype = ctypes.c_void_p
                    bitmap = create(280, 150, 1, 32, bytes(280 * 150 * 4))
                    assert bitmap
                    gui.SendMessage(h, c.STM_SETIMAGE, c.IMAGE_BITMAP, bitmap)
                gui.ShowWindow(h, c.SW_SHOWNOACTIVATE)
            target, cover = windows
            edit = gui.CreateWindowEx(0, "EDIT", "", c.WS_CHILD | c.WS_VISIBLE, 10, 50, 220, 40, target, 0, 0, None)
            password = gui.CreateWindowEx(
                0, "EDIT", "do-not-share", c.WS_CHILD | c.WS_VISIBLE | c.ES_PASSWORD, 10, 5, 180, 28, target, 0, 0, None
            )
            style = c.WS_CHILD | c.WS_VISIBLE | c.BS_AUTOCHECKBOX
            button = gui.CreateWindowEx(0, "BUTTON", "Check", style, 10, 100, 120, 35, target, 0, 0, None)
            gui.SetWindowPos(cover, c.HWND_TOPMOST, 40, 40, 280, 150, c.SWP_NOACTIVATE)
            if modal:
                popup = gui.CreateWindowEx(0, "STATIC", "dialog", c.WS_POPUP | c.SS_WHITERECT,
                                           10, 10, 130, 80, target, 0, 0, None)
                gui.CreateWindowEx(0, "BUTTON", "Confirm", style, 5, 10, 100, 30, popup, 0, 0, None)
                windows.append(popup)
            if focus:
                gui.SetFocus(password if focus == "password" else edit)
            ready.put((identity(target), cover, edit, button, *windows[2:]))
            while not stop.wait(0.005):
                gui.PumpWaitingMessages()
        except Exception as exc:
            ready.put(exc)
        finally:
            for h in reversed(windows):
                gui.DestroyWindow(h)
            if bitmap:
                gui.DeleteObject(bitmap)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        handles = ready.get(timeout=5)
        if isinstance(handles, Exception):
            raise handles
        yield handles
    finally:
        stop.set()
        thread.join(timeout=2)


@desktop_only
@pytest.mark.parametrize("framed", [False, True])
def test_private_capture_matches_outer_window_even_under_cover(framed):
    import win32gui as gui
    from freefall.capture.window_win import WindowCapture
    from freefall.window_session import bind

    with fixture_windows(framed=framed) as (target, cover, *_):
        bound = bind(target)
        capture = WindowCapture(bound)
        try:
            image, display = capture.grab_current(640)
            assert image.size == (display.width_pt, display.height_pt)
            if framed:
                assert image.size != gui.GetClientRect(target.hwnd)[2:]
            point = gui.ClientToScreen(target.hwnd, (205, 40))
            assert gui.WindowFromPoint(point) == cover
            assert image.getpixel((point[0] - display.x, point[1] - display.y)) == (255, 255, 255)
        finally:
            capture.close()


@desktop_only
def test_private_capture_rejects_black_window():
    from freefall.capture.window_win import WindowCapture
    from freefall.window_session import bind, identity

    with fixture_windows(black=True) as (_, cover, *_):
        capture = WindowCapture(bind(identity(cover)))
        try:
            with pytest.raises(RuntimeError, match="空白"):
                capture.grab_current(640)
        finally:
            capture.close()


@contextmanager
def native_controls(target):
    from pathlib import Path

    exe = Path(__file__).resolve().parents[1] / "build" / "Freefall.exe"
    if not exe.exists():
        pytest.skip("Build the desktop client before running UIA checks")
    with subprocess.Popen(
        [str(exe), "--uia"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8"
    ) as helper:
        timer = threading.Timer(15, helper.kill)
        timer.start()

        def send(op, **options):
            payload = dict(window=asdict(target), background=True, keep=[], op=op)
            helper.stdin.write(json.dumps({**payload, **options}) + "\n")
            helper.stdin.flush()
            return json.loads(helper.stdout.readline())

        try:
            yield send
        finally:
            try:
                helper.stdin.close()
                helper.wait(timeout=2)
            except (BrokenPipeError, subprocess.TimeoutExpired):
                helper.kill()
            finally:
                timer.cancel()


@desktop_only
def test_uia_tracking_and_native_patterns():
    import win32con as c
    import win32gui as gui

    from freefall.window_session import bind, window_bounds

    with fixture_windows() as (target, _, edit, button):
        x, y, right, bottom = window_bounds(target.hwnd)
        with native_controls(target) as send:
            result = send("read", bounds=[x, y, right - x, bottom - y], limit=150, table="a")
            assert "do-not-share" not in str(result)
            assert sum(e["role"] == "AXTextField" for e in result["elements"]) == 1
            anchors = {e["role"]: "a:" + str(e["n"]) for e in result["elements"]}
            toggle = anchors["AXCheckBox"]
            assert send("el_press", anchor=toggle, background=False).get("failed")
            assert not gui.SendMessage(button, c.BM_GETCHECK, 0, 0)
            native = send("el_press", anchor=toggle)
            assert native["hwnd"] == button
            assert not gui.SendMessage(button, c.BM_GETCHECK, 0, 0)
            source = BackgroundInput(bind(target))
            press = Command("el_press", {}, "press #1")
            with pytest.raises(RuntimeError):
                source.apply_control(press, edit, gui.GetWindowRect(edit))
            with pytest.raises(RuntimeError):
                source.apply_control(press, button, [0, 0, 0, 0])
            source.apply_control(press, button, native["bounds"])
            assert gui.SendMessage(button, c.BM_GETCHECK, 0, 0)
            focus = send("el_focus", anchor=anchors["AXTextField"])
            assert focus["hwnd"] == edit
            native = send("el_type", anchor=anchors["AXTextField"], text="新的文字")
            assert native["hwnd"] == edit
            replace_text = Command("el_type", {"text": "新的文字"}, 'type #2 "新的文字"')
            source.apply_control(replace_text, edit, native["bounds"])
            assert gui.GetWindowText(edit) == "新的文字"
            gui.MoveWindow(button, 30, 90, 120, 35, True)
            assert send("track", keep=[toggle])["offsets"][toggle] == [20, -10]
            assert send("el_press", anchor=toggle).get("error") == "stale_target"
            gui.ShowWindow(button, c.SW_HIDE)
            assert toggle not in send("track", keep=[toggle])["offsets"]


@desktop_only
def test_live_window_with_native_controls(monkeypatch, tmp_path):
    import win32con as c
    import win32gui as gui

    from freefall.desktop import Desktop
    from test_desktop_live import InteractiveBackend, WINDOW_LIVE

    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    backend = InteractiveBackend()
    monkeypatch.setattr("freefall.live.make_backend", lambda *a, **kw: backend)
    approvals = []
    with fixture_windows() as (target, cover, edit, button), native_controls(target) as send:
        def respond(event):
            if event["type"] == "confirm":
                if event["action"]:
                    approvals.append(event)
                    if len(approvals) == 3:
                        gui.MoveWindow(button, 30, 90, 120, 35, True)
                ui.receive(dict(id=event["id"], allow=True))
            elif event["type"] == "uia":
                message = {k: v for k, v in event.items() if k not in {"type", "id"}}
                ui.receive(dict(id=event["id"], uia=send(**message)))

        async def act(role, **args):
            result = await backend.call("find")
            assert "do-not-share" not in str(result)
            (ref,) = [row["ref"] for row in result["controls"] if row["role"] == role]
            return await backend.call("act", ref=ref, **args)

        async def audio():
            yield b"\0" * 2400
            foreground = gui.GetForegroundWindow()
            assert (await act("checkbox", operation="press"))["ok"]
            assert gui.SendMessage(button, c.BM_GETCHECK, 0, 0)
            assert gui.GetForegroundWindow() == foreground, (target.hwnd, cover, "toggle")
            assert (await act("textfield", operation="type", text="实时操作"))["ok"]
            assert gui.GetWindowText(edit) == "实时操作"
            assert gui.GetForegroundWindow() == foreground, (target.hwnd, cover, "set value")
            assert (await act("checkbox", operation="press"))["error"] == "stale_target"
            assert gui.SendMessage(button, c.BM_GETCHECK, 0, 0)
            assert gui.GetWindowText(cover) == "cover"
            assert gui.GetForegroundWindow() == foreground
            scroll = await act("checkbox", operation="scroll", dy=100)
            assert scroll["ok"], scroll
            gui.MoveWindow(target.hwnd, 120, 120, 360, 250, True)
            async with asyncio.timeout(4):
                while ui.controls.source.target.display.x != 120:
                    await asyncio.sleep(0.05)
            assert (await act("textfield", operation="type", text="移动后输入"))["ok"]
            assert gui.GetWindowText(edit) == "移动后输入"
            gui.SendMessage(edit, c.EM_SETSEL, 2, 3)
            inserted = await act("textfield", operation="insert", text="并")
            assert inserted["ok"], inserted
            assert gui.GetWindowText(edit) == "移动并输入"
            await backend.close()
            await asyncio.Event().wait()

        monkeypatch.setattr("freefall.desktop_live.microphone", audio)
        ui = Desktop(respond)
        request = dict(WINDOW_LIVE, window=asdict(target))
        assert asyncio.run(asyncio.wait_for(ui.run(request), 12)) == 0
        assert len(approvals) == 6


@desktop_only
def test_pattern_driven_third_party_controls(tmp_path):
    from pathlib import Path

    import win32gui as gui

    from freefall._win32 import ensure_dpi_aware
    from freefall.window_session import identity, window_bounds

    ensure_dpi_aware()
    framework = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319"
    fixture = Path(__file__).resolve().parents[1] / "clients/windows/desktop/tests/CustomControls.cs"
    exe = tmp_path / "controls.exe"
    subprocess.run([
        str(framework / "csc.exe"), "/nologo", f"/out:{exe}", f"/lib:{framework / 'WPF'}",
        "/r:PresentationFramework.dll,PresentationCore.dll,WindowsBase.dll,System.Xaml.dll",
        "/r:UIAutomationTypes.dll,UIAutomationProvider.dll",
        str(fixture),
    ], check=True, timeout=15)
    try:
        with subprocess.Popen([str(exe)], stdout=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW) as app:
            timer = threading.Timer(20, app.kill)
            timer.start()
            try:
                hwnd = int(app.stdout.readline())
                target = identity(hwnd)
                x, y, right, bottom = window_bounds(hwnd)
                with native_controls(target) as send:
                    result = send("read", bounds=[x, y, right - x, bottom - y], limit=150, table="test")
                    assert "private-original" not in str(result)
                    controls = {row["title"]: row for row in result["elements"]}
                    assert controls["Apply"]["actions"] == ["press"], result
                    assert controls["Destination"]["actions"] == ["type"]
                    assert controls["Locked"]["actions"] == []

                    def apply(name, op, text=""):
                        return send(op, anchor="test:" + str(controls[name]["n"]), text=text)

                    assert apply("Locked", "el_type", "no").get("error")
                    assert apply("Apply", "el_press")["ok"]
                    for _ in range(50):
                        if gui.GetWindowText(hwnd) == "Applied":
                            break
                        threading.Event().wait(0.01)
                    assert gui.GetWindowText(hwnd) == "Applied"
                    assert apply("Destination", "el_type", "已更新")["ok"]
                    assert gui.GetWindowText(hwnd) == "已更新"
                    from freefall.window_session import bind

                    exercise_editor(bind(target), send)
            finally:
                timer.cancel()
                app.kill()
    finally:
        exe.unlink(missing_ok=True)


@desktop_only
@pytest.mark.parametrize("routed,overview", [(False, False), (True, False), (True, True)])
def test_cross_window_delegate_isolated_live_session(monkeypatch, tmp_path, routed, overview):
    import win32con as c
    import win32gui as gui

    from freefall.desktop import Desktop
    from freefall.providers.fake import FakeProvider
    from test_desktop_live import InteractiveBackend, WINDOW_LIVE

    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    backend = InteractiveBackend()
    planner = FakeProvider()
    monkeypatch.setattr("freefall.live.make_backend", lambda *a, **kw: backend)
    monkeypatch.setattr("freefall.providers.get_provider", lambda *a, **kw: planner)
    frames, scopes, states, prompts = [], [], [], []
    send_frame = backend.send_frame

    async def capture_frame(frame, note=""):
        if overview:
            assert frame.width > frame.display.width_pt
        frames.append(frame.display.display_id)
        return await send_frame(frame, note)

    backend.send_frame = capture_frame
    with fixture_windows() as first, fixture_windows() as second:
        with native_controls(first[0]) as a, native_controls(second[0]) as b:
            def respond(event):
                if event["type"] == "scope":
                    scopes.append(event["window"])
                if event["type"] == "job":
                    states.append(event["state"])
                if event["type"] == "confirm":
                    prompts.append(event)
                    ui.receive(dict(id=event["id"], allow=True))
                elif event["type"] == "uia":
                    send = (a, b)[ui.active_window - 1]
                    message = {k: v for k, v in event.items() if k not in {"type", "id"}}
                    ui.receive(dict(id=event["id"], uia=send(**message)))

            async def audio():
                yield b"\0" * 2400
                while not frames:
                    await asyncio.sleep(0.01)
                call = backend.call
                controls = (await call("find"))["controls"]
                caption = next(row["name"] for row in controls if row["role"] == "checkbox")
                assert (await call("task", op="switch", window=2))["ok"]
                while frames[-1] != second[0].hwnd:
                    await asyncio.sleep(0.01)
                controls = (await call("find"))["controls"]
                ids = {row["role"]: int(row["ref"].split(".")[1]) for row in controls}
                planner.scripts = [
                    f'type #{ids["textfield"]} "{caption}"\npress #{ids["checkbox"]}\ndone "finished"\n',
                    'done "finished"\n',
                ]
                if routed:
                    planner.scripts.insert(0, f'done "{caption}"\n')
                    plan = [dict(window=1, text="读取选项名称"), dict(window=2, text="填入上一窗口的结果并勾选")]
                    assert (await call("task", op="delegate", steps=plan))["ok"]
                else:
                    assert (await call("task", op="delegate", text=f"填写 {caption} 并勾选"))["ok"]
                while not states or states[-1] == "running":
                    await asyncio.sleep(0.02)
                assert gui.GetWindowText(first[2]) == ""
                assert gui.GetWindowText(second[2]) == caption == "Check"
                assert not gui.SendMessage(first[3], c.BM_GETCHECK, 0, 0)
                assert gui.SendMessage(second[3], c.BM_GETCHECK, 0, 0)
                assert all(not row["images"] for row in planner.calls)
                assert states[-1] == "done", states
                await backend.close()
                await asyncio.Event().wait()

            monkeypatch.setattr("freefall.desktop_live.microphone", audio)
            ui = Desktop(respond)
            request = dict(WINDOW_LIVE, window=asdict(first[0]), partners=[asdict(second[0])], provider="ollama:vision",
                           overview=overview, authorization="task" if overview else None)
            assert asyncio.run(asyncio.wait_for(ui.run(request), 12)) == 0
            assert scopes == ([2, 1, 2] if routed else [2]) and frames[0] == first[0].hwnd
            if overview:
                assert len([p for p in prompts if p["text"].startswith("切换到窗口")]) == 1
                assert len([p for p in prompts if p["action"]]) == 2


@desktop_only
def test_private_preview_worker(monkeypatch, tmp_path):
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    with fixture_windows() as (target, *_):
        request = {"provider": "fake:demo", "text": "示例", "private": True, "window": asdict(target)}
        with subprocess.Popen(
            [sys.executable, "-I", "-B", "-X", "utf8", "-m", "freefall.desktop"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as child:
            try:
                child.stdin.write(json.dumps(request).encode() + b"\n")
                child.stdin.flush()
                code = child.wait(timeout=12)
                events = [json.loads(line) for line in child.stdout]
                assert code == 0, events[-3:]
                assert events[-1]["type"] == "result"
                from freefall.window_session import window_bounds

                x, y, right, bottom = window_bounds(target.hwnd)
                points = [e["point"] for e in events if e.get("point")]
                assert points and all(x <= px < right and y <= py < bottom for px, py in points)
            finally:
                if child.poll() is None:
                    child.kill()


def test_follow_window_keeps_new_geometry_even_for_identical_pixels():
    from PIL import Image

    from freefall.capture.capturer import Capturer

    original = WindowTarget(WindowId(**IDENTITY), (100, 100, 300, 200))
    moved = replace(original, bounds=(-100, 50, 100, 150))

    class Source:
        name = "fixture"
        displays = iter([original.display, moved.display])

        def grab_current(self, edge):
            return Image.new("RGB", (200, 100), "white"), next(self.displays)

    cap = Capturer(Source(), original.display, SessionClock())
    first, second = cap.capture_once(), cap.capture_once()
    assert first.display == original.display and second.display == moved.display
    assert second.changed and second.seq > first.seq


@desktop_only
def test_real_capture_follows_resize_and_move():
    import win32gui as gui

    from freefall.capture.window_win import WindowCapture
    from freefall.window_session import bind

    with fixture_windows() as (target, *_):
        original = bind(target)
        capture = WindowCapture(original)
        try:
            gui.MoveWindow(target.hwnd, 110, 110, 355, 233, True)
            image, display = capture.grab_current(640)
            assert image.size == (355, 233) and display.x == 110 and display.y == 110
            with pytest.raises(RuntimeError):
                original.check()
        finally:
            capture.close()


def test_discovery_only_offers_unselected_windows_of_same_process():
    from freefall.window_session import related

    root = WindowId(**IDENTITY)
    options = [dict(title="窗", window=dict(IDENTITY, hwnd=idx, **change))
               for idx, change in enumerate([{}, {"started": 999}, {"pid": 55}, {"thread": 99}], 1)]
    options.append(dict(title="own", window=IDENTITY))
    assert [item["window"]["hwnd"] for item in related(root, [root], options)] == [1, 4]


@pytest.mark.parametrize("choice", [None, False, -1, 0, 1, 2])
def test_related_window_selection_is_local_and_explicit(monkeypatch, choice):
    from freefall.desktop import Desktop

    root = WindowId(**IDENTITY)
    siblings = [dict(title=f"local-{i}", window=dict(IDENTITY, hwnd=i)) for i in (7, 8)]
    events = []

    def respond(event):
        events.append(event)
        if event["type"] == "confirm":
            assert len(event["choices"]) == 2
            ui.receive(dict(id=event["id"], allow=True, choice=choice))

    ui = Desktop(respond)
    ui.targets = [WindowTarget(root, (0, 0, 100, 100))]
    monkeypatch.setattr("freefall.window_session.choices", lambda: siblings)
    monkeypatch.setattr("freefall.window_session.bind", lambda w: WindowTarget(w, (0, 0, 100, 100)))
    added = asyncio.run(ui.discover())
    assert added is (type(choice) is int and 0 <= choice < 2)
    if added:
        assert ui.targets[-1].identity.hwnd == 7 + choice
        assert events[-1]["type"] == "added"
    assert ui.active_window == 1


def test_geometry_change_invalidates_a_pending_input(monkeypatch):
    target = WindowTarget(WindowId(**IDENTITY), (0, 0, 400, 200))
    moved = replace(target, bounds=(200, 0, 600, 200))
    from types import SimpleNamespace

    source = SimpleNamespace(target=moved)
    backend = BackgroundInput(target, source)
    posted = []
    monkeypatch.setattr(backend, "post", posted.append)
    frame = Frame(b"", 400, 200, 0, display=target.display)
    result = asyncio.run(Executor(backend, SessionClock(), live=True).execute(
        Command("scroll", dict(x=10, y=10, dx=0, dy=100), "scroll 10 10 0 100"), frame
    ))
    assert result.error and not result.injected and not posted


@desktop_only
def test_same_wpf_host_two_private_previews(monkeypatch, tmp_path):
    """Exercise the packaged pipe protocol with real window capture, twice."""
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    with fixture_windows() as (target, *_):
        request = dict(provider="fake:demo", text="示例", private=True, window=asdict(target))

        async def run():
            child = await asyncio.create_subprocess_exec(
                sys.executable, "-I", "-B", "-X", "utf8", "-m", "freefall.desktop", "--project-env", "--serve",
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=tmp_path,
            )
            try:
                for seq in (1, 2):
                    child.stdin.write(json.dumps(dict(seq=seq, request=request)).encode() + b"\n")
                    await child.stdin.drain()
                    types = []
                    while (event := json.loads(await child.stdout.readline()))["type"] != "end":
                        types.append(event["type"])
                    assert event == dict(type="end", seq=seq, code=0)
                    assert types[-1] == "result" and "error" not in types
                child.stdin.close()
                assert await child.wait() == 0
            finally:
                if child.returncode is None:
                    child.kill()
                    await child.wait()

        asyncio.run(asyncio.wait_for(run(), 20))


@desktop_only
def test_background_local_selection_contracts():
    import win32gui as gui
    import win32con as c

    from freefall.act.mapping import Mapping
    from freefall.commands import parse_line
    from freefall.window_session import bind

    with fixture_windows() as (target, cover, edit, button):
        source = BackgroundInput(bind(target))
        source.apply_control(Command("el_focus", {}, "focus #1"), edit, gui.GetWindowRect(edit))
        gui.SetWindowText(edit, "one two three")
        mapping = Mapping(280, 150, 40, 40, 280, 150)
        before = gui.GetForegroundWindow()

        def selection():
            import win32api
            state = gui.SendMessage(edit, c.EM_GETSEL, 0, 0)
            return win32api.LOWORD(state), win32api.HIWORD(state)

        assert source.special(parse_line("press ctrl+a"), mapping)
        assert selection() == (0, 13)
        assert source.special(parse_line("press ctrl+end"), mapping)
        assert selection() == (13, 13)
        assert source.special(parse_line("double 15 55"), mapping)
        assert selection() == (0, 3)
        assert source.special(parse_line("drag 12 55 80 55"), mapping)
        start, end = selection()
        assert start < end
        with pytest.raises(RuntimeError):
            source.special(parse_line("drag 12 55 80 110"), mapping)
        with pytest.raises(RuntimeError):
            source.special(parse_line("double 15 12"), mapping)
        assert gui.GetForegroundWindow() == before
        assert gui.GetWindowText(edit) == "one two three"


@desktop_only
def test_wpf_waits_for_original_window_after_approval(monkeypatch, tmp_path):
    import pywintypes
    import win32con as c
    import win32gui as gui

    from freefall.desktop import Desktop

    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    with fixture_windows() as (target, cover, edit, _), native_controls(target) as send:
        gui.SetWindowText(edit, "pending")
        gui.SetWindowPos(cover, c.HWND_NOTOPMOST, 0, 0, 0, 0, c.SWP_NOMOVE | c.SWP_NOSIZE)
        # Windows can revoke foreground rights while other desktop tests run.
        # Never force focus away from another user application. Only the
        # initial acquisition is a prerequisite; both later switches must work.
        try:
            gui.SetForegroundWindow(target.hwnd)
        except pywintypes.error as exc:
            if exc.winerror != 0:
                raise
            pytest.skip("Windows denied initial foreground activation; run this test in its own process")
        switched = asyncio.Event()
        actions = []

        def respond(event):
            if event["type"] == "confirm":
                if event["action"] and not switched.is_set():
                    gui.SetForegroundWindow(cover)
                    switched.set()
                ui.receive(dict(id=event["id"], allow=True))
            elif event["type"] == "uia":
                request = {k: v for k, v in event.items() if k not in {"type", "id"}}
                assert request["foreground"]
                ui.receive(dict(id=event["id"], uia=send(**request)))
            elif event["type"] == "action":
                actions.append(event)

        ui = Desktop(respond)

        async def scenario():
            task = asyncio.create_task(ui.run(dict(
                text="press ctrl+a", local_only=True, background=True, uia=True,
                authorization="cautious", window=asdict(target), policy={"foreground": True},
            )))
            await switched.wait()
            await asyncio.sleep(0.4)
            assert gui.GetForegroundWindow() == cover and not task.done()
            assert not actions and gui.SendMessage(edit, c.EM_GETSEL, 0, 0) == 0
            gui.SetForegroundWindow(target.hwnd)
            assert await task == 0
            assert gui.SendMessage(edit, c.EM_GETSEL, 0, 0) == len("pending") << 16
            assert len(actions) == 2  # one focus, one shortcut

        asyncio.run(asyncio.wait_for(scenario(), 12))


@desktop_only
def test_local_shortcut_in_covered_window(monkeypatch, tmp_path):
    import win32api
    import win32con as c
    import win32gui as gui
    from freefall.desktop import Desktop

    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    with fixture_windows() as (target, cover, edit, button), native_controls(target) as send:
        gui.SetWindowText(edit, "typed 世界")
        foreground = gui.GetForegroundWindow()
        events = []

        def respond(event):
            events.append(event)
            if event["type"] == "confirm":
                ui.receive(dict(id=event["id"], allow=True))
            elif event["type"] == "uia":
                request = {k: v for k, v in event.items() if k not in {"type", "id"}}
                ui.receive(dict(id=event["id"], uia=send(**request)))

        ui = Desktop(respond)
        request = dict(text="press ctrl+a", local_only=True, background=True, uia=True, window=asdict(target))
        assert asyncio.run(asyncio.wait_for(ui.run(request), 12)) == 0, events[-1]
        state = gui.SendMessage(edit, c.EM_GETSEL, 0, 0)
        assert (win32api.LOWORD(state), win32api.HIWORD(state)) == (0, 8)
        assert gui.GetForegroundWindow() == foreground
        assert any(e.get("op") == "el_focus" for e in events)


@pytest.mark.parametrize("extra", [
    {"application_scope": 1}, {"application_scope": True, "uia": False},
    {"application_scope": True, "background": False},
    {"application_scope": True, "navigation": True},
])
def test_application_requires_private_supervised_control(extra):
    from freefall.desktop import prepare
    data = dict(provider="ollama:test", text="test", window=dict(pid=1, hwnd=2, started=3, thread=4),
                background=True, uia=True)
    with pytest.raises(ValueError):
        prepare({**data, **extra})


def test_application_binding_rejects_pid_reuse_and_foreign_popups():
    from freefall.window_session import WindowId, same_application
    root = WindowId(hwnd=7, pid=1, started=231, thread=2)
    assert same_application(root, replace(root, hwnd=8, thread=4))
    assert not same_application(root, replace(root, started=232))
    assert not same_application(root, replace(root, pid=5))


@desktop_only
def test_application_modal_switch_and_return():
    import win32gui as gui
    import win32con as c
    from freefall.capture.window_win import WindowCapture
    from freefall.window_session import bind

    with fixture_windows(modal=True) as (root, cover, edit, button, popup):
        capture = WindowCapture(bind(root), application=True)
        try:
            _, initial = capture.grab_current(640)
            gui.ShowWindow(popup, c.SW_SHOWNOACTIVATE)
            gui.EnableWindow(root.hwnd, False)
            assert initial.display_id == root.hwnd
            assert capture.grab_current(640)[1].display_id == popup
            stale = capture.target
            gui.EnableWindow(root.hwnd, True)
            gui.ShowWindow(popup, c.SW_HIDE)
            with pytest.raises(RuntimeError):
                capture.validate_scope(stale)
            assert capture.grab_current(640)[1] == initial
            assert capture.revision == 2
        finally:
            gui.EnableWindow(root.hwnd, True)
            capture.close()


@desktop_only
def test_native_insert_selection_and_shortcuts():
    import win32gui as gui
    from freefall.window_session import bind

    with fixture_windows() as (root, cover, edit, button), native_controls(root) as send:
        before = gui.GetForegroundWindow()
        gui.SetWindowText(edit, "Hello 世界")
        target = bind(root)
        exercise_editor(target, send, edit)
        assert gui.GetWindowText(edit) == "Hello 新内容"
        assert gui.GetForegroundWindow() == before



def exercise_editor(target, send, expected_hwnd=None):
    from freefall.commands import parse_line

    inputs = BackgroundInput(target)
    d = target.display
    rows = send("read", bounds=[d.x, d.y, d.width_pt, d.height_pt], limit=150, table="field")["elements"]
    edits = [row for row in rows if "focus" in row["actions"]]
    assert len(edits) == 1, rows
    field = send("el_focus", anchor="field:" + str(edits[0]["n"]))
    edit = field["hwnd"]
    if expected_hwnd:
        assert edit == expected_hwnd
    inputs.apply_control(Command("el_focus", {}, "focus #1"), edit, field["bounds"])
    for key in ("ctrl+home", "ctrl+right", "ctrl+shift+end"):
        assert inputs.special(parse_line("press " + key), None)
    assert inputs.special(parse_line('type "新内容"'), None)
    assert inputs._read_edit(target.identity.hwnd, edit) == "Hello 新内容"
    assert not inputs.special(parse_line("press alt+tab"), None)


def test_selection_boundary_and_surrogate_pairs():
    from freefall.window_session import edit_range

    assert edit_range("a😀中", 1, 1, {"shift", "right"}) == (1, 3)
    assert edit_range("a😀中", 3, 3, {"shift", "left"}) == (3, 1)
    assert edit_range("", 0, 0, {"control", "right"}) == (0, 0)
    assert edit_range("a b", 3, 3, {"control", "left"}) == (2, 2)
    with pytest.raises(ValueError):
        edit_range("😀", 1, 1, {"control", "a"})


@desktop_only
def test_application_local_live_delegate_edits_selection(monkeypatch, tmp_path):
    import win32gui as gui
    from freefall.desktop import Desktop
    from freefall.providers.fake import FakeProvider
    from test_desktop_live import InteractiveBackend, WINDOW_LIVE

    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    backend = InteractiveBackend()
    planner = FakeProvider()
    monkeypatch.setattr("freefall.live.make_backend", lambda *a, **kw: backend)
    monkeypatch.setattr("freefall.providers.get_provider", lambda *a, **kw: planner)
    with fixture_windows() as (target, cover, edit, button), native_controls(target) as send:
        gui.SetWindowText(edit, "Hello world")
        approvals = []
        completed = asyncio.Event()

        def respond(e):
            if e["type"] == "confirm":
                approvals.append(e)
                ui.receive(dict(id=e["id"], allow=True))
            elif e["type"] == "uia":
                request = {k: v for k, v in e.items() if k not in {"type", "id"}}
                ui.receive(dict(id=e["id"], uia=send(**request)))
            elif e["type"] == "job" and e["state"] != "running":
                completed.set()

        async def audio():
            yield b"\0" * 2400
            items = (await backend.call("find"))["controls"]
            item = next(i for i in items if "focus" in i["actions"])
            n = item["ref"].split(".")[-1]
            planner.scripts = [f'focus #{n}\npress ctrl+end\npress ctrl+shift+left\ntype "世界"\n', 'done "updated"\n']
            result = await backend.call("task", op="delegate", text="replace the last word")
            assert result["ok"]
            await completed.wait()
            assert gui.GetWindowText(edit) == "Hello 世界"
            assert (await backend.call("task", op="status"))["state"] == "done"
            assert "同一进程" in approvals[0]["text"]
            assert "同一进程" in approvals[1]["text"]
            await backend.close()
            await asyncio.Event().wait()

        monkeypatch.setattr("freefall.desktop_live.microphone", audio)
        ui = Desktop(respond)
        request = dict(WINDOW_LIVE, window=asdict(target), provider="ollama:test", application_scope=True)
        assert asyncio.run(asyncio.wait_for(ui.run(request), 13)) == 0


@desktop_only
def test_live_modal_uses_new_controls_and_invalidates_old_refs(monkeypatch, tmp_path):
    import win32con as c
    import win32gui as gui
    from freefall.desktop import Desktop
    from freefall.window_session import identity
    from test_desktop_live import InteractiveBackend, WINDOW_LIVE

    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    backend = InteractiveBackend()
    monkeypatch.setattr("freefall.live.make_backend", lambda *a, **kw: backend)
    with fixture_windows(modal=True) as (target, _, _, button, popup), native_controls(target) as parent, \
            native_controls(identity(popup)) as child:
        changes = asyncio.Queue()
        current = target.hwnd
        helpers = {current: parent, popup: child}

        def respond(event):
            nonlocal current
            if event["type"] == "confirm":
                ui.receive(dict(id=event["id"], allow=True))
            elif event["type"] == "app_window":
                current = event["identity"]["hwnd"]
                changes.put_nowait(current)
            elif event["type"] == "uia":
                request = {k: v for k, v in event.items() if k not in {"type", "id"}}
                ui.receive(dict(id=event["id"], uia=helpers[current](**request)))

        async def checkbox():
            controls = (await backend.call("find"))["controls"]
            return next(item["ref"] for item in controls if item["role"] == "checkbox")

        async def audio():
            yield b"\0" * 2400
            original = await checkbox()
            gui.ShowWindow(popup, c.SW_SHOWNOACTIVATE)
            gui.EnableWindow(target.hwnd, False)
            assert await changes.get() == popup
            assert not (await backend.call("act", ref=original, operation="press"))["ok"]
            ref = await checkbox()
            assert (await backend.call("act", ref=ref, operation="press"))["ok"]
            dialog_button = gui.FindWindowEx(popup, 0, "BUTTON", None)
            assert gui.SendMessage(dialog_button, c.BM_GETCHECK, 0, 0)
            gui.EnableWindow(target.hwnd, True)
            gui.ShowWindow(popup, c.SW_HIDE)
            assert await changes.get() == target.hwnd
            assert await checkbox() != original
            assert not gui.SendMessage(button, c.BM_GETCHECK, 0, 0)
            await backend.close()
            await asyncio.Event().wait()

        monkeypatch.setattr("freefall.desktop_live.microphone", audio)
        ui = Desktop(respond)
        request = dict(WINDOW_LIVE, window=asdict(target), application_scope=True)
        assert asyncio.run(asyncio.wait_for(ui.run(request), 13)) == 0



@desktop_only
@pytest.mark.parametrize("decision,expected", [
    ("approve", "A新🙂Z"), ("deny", "AoldZ"), ("move", "AoldZ"), ("cancel", "AoldZ"),
])
def test_answer_write_revalidates_selection(decision, expected):
    import win32con as c
    import win32gui as gui
    from freefall.desktop import Desktop

    with fixture_windows() as (target, cover, edit, button), native_controls(target) as send:
        gui.SetWindowText(edit, "AoldZ")
        gui.SendMessage(edit, c.EM_SETSEL, 1, 4)
        events = []

        def respond(event):
            events.append(event)
            if event["type"] == "confirm":
                picking = "choices" in event
                if not picking and decision == "move":
                    gui.SendMessage(edit, c.EM_SETSEL, 0, 1)
                allow = decision != ("cancel" if picking else "deny")
                ui.receive(dict(id=event["id"], allow=allow, choice=0))
            elif event["type"] == "uia":
                ui.receive(dict(id=event["id"], uia=send(**{k: v for k, v in event.items() if k not in {"type", "id"}})))

        ui = Desktop(respond)
        result = asyncio.run(ui.run(dict(write_answer="新🙂", window=asdict(target))))
        assert (result == 0) == (decision == "approve"), events[-1]
        assert gui.GetWindowText(edit) == expected
        assert not any(e["type"] == "action" for e in events)



@desktop_only
def test_live_pcm_output_device_drains_silence():
    import time
    from freefall.audio.winmm import Player, WHDR_DONE, RATE, BLOCK_MS

    with Player() as player:
        player.write(bytes(RATE * 2 * BLOCK_MS // 1000))
        deadline = time.monotonic() + 2
        while not player.pending[0][0].flags & WHDR_DONE and time.monotonic() < deadline:
            time.sleep(0.01)
        assert player.pending[0][0].flags & WHDR_DONE
        player.write(bytes(RATE * 2 * BLOCK_MS // 1000))
        player.flush()
        assert not player.pending


@desktop_only
@pytest.mark.parametrize("change", ["range", "value", "unchanged"])
def test_summon_remembers_only_the_focused_selection(change):
    import win32con as c
    import win32gui as gui

    with fixture_windows(focus=True) as (target, _, edit, _), native_controls(target) as send:
        gui.SetWindowText(edit, "prefix old tail")
        gui.SendMessage(edit, c.EM_SETSEL, 7, 10)
        assert send("remember") == {"length": 3}
        assert send("selection") == {"text": "old"}
        if change == "range":
            gui.SendMessage(edit, c.EM_SETSEL, 0, 1)
        elif change == "value":
            gui.SetWindowText(edit, "changed")
            gui.SendMessage(edit, c.EM_SETSEL, 7, 10)
        result = send("insert", text="新🙂")
        assert bool(result.get("verified")) == (change == "unchanged")
        assert gui.GetWindowText(edit) == {"range": "prefix old tail", "value": "changed",
                                          "unchanged": "prefix 新🙂 tail"}[change]
        assert not send("insert", text="again").get("verified")


@desktop_only
def test_summon_never_remembers_password_or_accepts_background_denial():
    with fixture_windows(focus="password") as (target, _, _, _), native_controls(target) as send:
        assert send("remember", background=False).get("failed")
        assert send("remember").get("error")
        assert send("selection").get("error")
        assert send("insert", text="test").get("error")


@desktop_only
def test_summon_inserts_at_caret_without_erasing_neighbors():
    import win32con as c
    import win32gui as gui

    with fixture_windows(focus=True) as (target, _, edit, _), native_controls(target) as send:
        gui.SetWindowText(edit, "左右")
        gui.SendMessage(edit, c.EM_SETSEL, 1, 1)
        assert send("remember") == {"length": 0}
        assert send("insert", text="中").get("verified")
        assert gui.GetWindowText(edit) == "左中右"


@desktop_only
def test_application_canvas_and_private_preview():
    import base64
    import io
    import win32con as c
    import win32gui as gui
    from PIL import Image
    from freefall.desktop_scope import preview, siblings
    from freefall.window_session import bind

    with fixture_windows(modal=True) as (root, cover, edit, button, popup):
        gui.ShowWindow(cover, c.SW_HIDE)
        gui.ShowWindow(popup, c.SW_SHOWNOACTIVATE)
        assert {t.identity.hwnd for t in siblings(bind(root))} >= {root.hwnd, popup}
        jpg = preview(dict(window=asdict(root), canvas=True))
        image = Image.open(io.BytesIO(base64.b64decode(jpg)))
        assert image.width >= 310 and image.height >= 180
        assert image.getpixel((5, 160)) == (0, 0, 0)


@desktop_only
@pytest.mark.parametrize("allow", [False, True])
def test_remote_window_action_is_bound_to_local_table(monkeypatch, tmp_path, allow):
    from brain_host import as_brain_host
    from websockets.asyncio.server import serve
    from freefall.desktop import Desktop
    from freefall.desktop_remote import send
    import win32con as c
    import win32gui as gui

    as_brain_host(monkeypatch, "windows")
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    seen = []

    async def socket(ws):
        await ws.recv()
        await send(ws, "session.created", provider="test")
        table = json.loads(await ws.recv())["data"]
        assert "do-not-share" not in json.dumps(table)
        row = next(e for e in table["elements"] if e.get("title") == "Check")
        await ws.recv()
        await ws.recv()
        ref = dict(n=row["n"], table=table["table"])
        await send(ws, "computer.commands", cmds=[dict(mode="background", cmd_id="one", frame_seq=1,
                   element=ref, line=f"press #{row['n']}")])
        async for raw in ws:
            if isinstance(raw, str) and json.loads(raw)["type"] == "computer.command.results":
                seen.append(json.loads(raw)["data"]["results"][0]["ok"])
                if allow:
                    await send(ws, "task.updated", origin="user", state="done")
                return

    with fixture_windows() as (target, cover, editor, button), native_controls(target) as rpc:
        def respond(event):
            if event["type"] == "confirm":
                ui.receive({"id": event["id"], "allow": allow or not event["action"]})
        ui = Desktop(respond)

        async def control(**kwargs):
            return await asyncio.to_thread(rpc, **kwargs)
        ui.automation = control

        async def run():
            async with serve(socket, "127.0.0.1", 0) as server:
                url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
                await ui.run(dict(REQUEST, window=asdict(target), uia=True, brain_url=url))
        asyncio.run(asyncio.wait_for(run(), 12))
        assert seen == [allow]
        assert bool(gui.SendMessage(button, c.BM_GETCHECK, 0, 0)) == allow
