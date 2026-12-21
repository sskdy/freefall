"""Bind private capture and background input to the same Windows window.

Only the picker returns captions. They never enter a model request.
"""

from __future__ import annotations

import os
import sys
import re
from dataclasses import asdict, dataclass, fields

from .act.keys import MODIFIERS
from .types import DisplayGeometry

# Bound synchronous control queries so one unresponsive window cannot
# indefinitely block the planner or Esc handler.
CONTROL_TIMEOUT_MS = 150
MAX_WINDOWS = 4  # Bound the number of windows shown together in a consent prompt.


@dataclass(frozen=True)
class WindowId:
    hwnd: int
    pid: int
    thread: int
    started: int

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw, dict) or set(raw) != {f.name for f in fields(cls)}:
            raise ValueError("请选择要共享的窗口")
        if any(type(v) is not int or not 0 < v < 2**63 for v in raw.values()):
            raise ValueError("无效的窗口标识")
        return cls(**raw)


@dataclass(frozen=True)
class WindowTarget:
    identity: WindowId
    bounds: tuple[int, int, int, int]

    def verify(self, current, bounds):
        if self.identity != current or self.bounds != bounds:
            raise RuntimeError("窗口已变化，请重新选择窗口")

    @property
    def display(self):
        x, y, right, bottom = self.bounds
        return DisplayGeometry(self.identity.hwnd, x, y, right - x, bottom - y, 1.0)

    def refreshed(self):
        """Follow geometry, never a replacement process or a different handle."""
        h = self.identity.hwnd
        bounds = window_bounds(h)
        if identity(h) != self.identity:
            raise RuntimeError("窗口所属进程已变化，请重新选择窗口")
        return WindowTarget(self.identity, bounds)

    def check(self):
        h = self.identity.hwnd
        self.verify(identity(h), window_bounds(h))
        return h


def identity(hwnd):
    import win32api
    import win32con
    import win32process

    thread, pid = win32process.GetWindowThreadProcessId(hwnd)
    process = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    try:
        created = win32process.GetProcessTimes(process)["CreationTime"]
        return WindowId(hwnd, pid, thread, round(created.timestamp() * 1000))
    finally:
        process.Close()


def window_bounds(hwnd):
    import win32con as c
    import win32gui as gui

    if not gui.IsWindowVisible(hwnd) or gui.IsIconic(hwnd) or gui.GetAncestor(hwnd, c.GA_ROOT) != hwnd:
        raise RuntimeError("请保持共享窗口可见且未最小化")
    left, top, right, bottom = gui.GetWindowRect(hwnd)
    width, height = right - left, bottom - top
    # Two 32-bit surfaces plus a conversion buffer, budgeted for one 5K window.
    if min(width, height) <= 0 or width * height > 5120 * 2880:
        raise RuntimeError("窗口尺寸无效或过大，请调整窗口大小")
    return left, top, right, bottom


def bind(selected):
    from ._win32 import ensure_dpi_aware

    ensure_dpi_aware()
    target = WindowTarget(selected, window_bounds(selected.hwnd))
    target.check()
    return target


def choices():
    import win32con as c
    import win32gui as gui
    import pywintypes

    from ._win32 import ensure_dpi_aware

    ensure_dpi_aware()
    windows = []
    excluded = {os.getpid(), os.getppid()}

    def visit(hwnd, _):
        try:
            if gui.GetWindowLong(hwnd, c.GWL_EXSTYLE) & c.WS_EX_TOOLWINDOW:
                return
            window_bounds(hwnd)
            title = gui.GetWindowText(hwnd)
            if title:
                item = identity(hwnd)
                if item.pid not in excluded:
                    windows.append({"title": title[:160], "window": asdict(item)})
        except (pywintypes.error, RuntimeError, OSError):
            # Top-level windows can disappear during enumeration.
            return

    gui.EnumWindows(visit, None)
    return windows


def same_application(root, other):
    return (root.pid, root.started) == (other.pid, other.started)


def application_target(root, previous):
    """Follow a foreground sibling or a modal owned by the current window.
    Never traverse other applications or silently replace a closed root.
    """
    import pywintypes
    import win32con as c
    import win32gui as gui
    import win32process

    root = root.refreshed()

    def candidate(hwnd):
        try:
            if hwnd and win32process.GetWindowThreadProcessId(hwnd)[1] == root.identity.pid:
                other = identity(hwnd)
                if same_application(root.identity, other):
                    return WindowTarget(other, window_bounds(hwnd))
        except (pywintypes.error, RuntimeError, OSError):
            pass
        return None

    current = candidate(gui.GetForegroundWindow())
    if not current:
        current = candidate(previous.identity.hwnd) or root
    # GW_ENABLEDPOPUP returns the enabled popup for a disabled owner.
    # It can be an external process, which is never part of this scope.
    if not gui.IsWindowEnabled(current.identity.hwnd):
        popup = candidate(gui.GetWindow(current.identity.hwnd, c.GW_ENABLEDPOPUP))
        if popup and gui.IsWindowEnabled(popup.identity.hwnd):
            return popup
    return current


def owned_popup(root, other):
    """Only a direct owner relationship can nominate another process for review."""
    if sys.platform != "win32":
        return False
    import pywintypes
    import win32con
    import win32gui

    try:
        return (win32gui.GetWindow(other.hwnd, win32con.GW_OWNER) == root.hwnd
                and identity(root.hwnd) == root and identity(other.hwnd) == other)
    except (pywintypes.error, OSError, RuntimeError):
        return False


def related(root, selected, options, *, include_owned=False):
    """Only offer sibling top-level windows of the same process instance."""
    known = {item.hwnd for item in selected}
    for item in options:
        other = WindowId.parse(item["window"])
        if other.hwnd not in known and (
            same_application(root, other) or (include_owned and owned_popup(root, other))
        ):
            known.add(other.hwnd)
            yield item


def native_edit(name):
    # Windows registers Edit and versioned RichEdit classes (e.g. RICHEDIT50W).
    return name.casefold() == "edit" or name.casefold().startswith("richedit")


def text_offset(text, units):
    """Translate a Windows UTF-16 position to a Python code-point offset."""
    raw = text.encode("utf-16-le")
    if not 0 <= units <= len(raw) // 2:
        raise ValueError("选区已变化")
    return len(raw[:units * 2].decode("utf-16-le"))


def edit_range(text, start, end, keys):
    """Selection motion, with the far edge as anchor for shift extensions."""
    a, b = text_offset(text, start), text_offset(text, end)
    extend = "shift" in keys
    if "a" in keys:
        return 0, len(text.encode("utf-16-le")) // 2
    forward = "right" in keys or "end" in keys
    pos = b if forward else a
    if "home" in keys or "end" in keys:
        pos = len(text) if forward else 0
    elif "control" in keys:
        # Walk a single bounded string, counting Unicode characters before converting back.
        starts = (m.start() for m in re.finditer(r"\w+|[^\w\s]+", text))
        if forward:
            pos = next((x for x in starts if x > pos), len(text))
        else:
            pos = max((x for x in starts if x < pos), default=0)
    else:
        pos = max(0, min(len(text), pos + (1 if forward else -1)))
    edge = len(text[:pos].encode("utf-16-le")) // 2
    return ((start if forward else end) if extend else edge), edge


class BackgroundInput:
    """Targeted window messages. No SendInput, clipboard or foreground fallback."""

    def __init__(self, target, source=None):
        self.source = source
        self.focus = None
        self.target = target
        self.selected = None
        self.pressed = None

    def checked_root(self):
        root = self.target.check()
        if self.focus and not self.focus.active(self.target):
            raise RuntimeError("stale_target")
        return root

    def bind_frame(self, frame):
        if self.source is None:
            return
        current = self.source.target
        if getattr(self.source, "application", False):
            self.source.validate_scope(current)
            if not frame or current.display != frame.display or frame.meta.get("revision") != self.source.revision:
                raise RuntimeError("stale_target")
        if not frame or current.display != frame.display:
            raise RuntimeError("窗口已移动，请重新定位")
        current.check()
        if current != self.target:
            self.target = current
            self.pressed = self.selected = None

    def validate(self, events):
        from .act.windows import VK_NAMES

        for e in events:
            if e.flags or e.key in MODIFIERS or e.kind == "mouse_drag":
                raise ValueError("此控件不支持该组合键或拖动方式")
            if e.kind in {"key_down", "key_up"} and e.key not in VK_NAMES:
                raise ValueError("此按键无法在后台发送")
            if e.kind in {"mouse_down", "mouse_up"} and (e.x is None or e.y is None):
                raise ValueError("后台点击需要明确的目标位置")
            if e.kind in {"mouse_down", "mouse_up"} and (e.button != "left" or e.click_state != 1):
                raise ValueError("后台模式仅支持单击")

    def _check_child(self, root, hwnd):
        import win32gui as gui
        import win32process

        if not hwnd or (root != hwnd and not gui.IsChild(root, hwnd)):
            raise RuntimeError("输入目标不在共享窗口内")
        if win32process.GetWindowThreadProcessId(hwnd)[1] != self.target.identity.pid:
            raise RuntimeError("子窗口属于其他进程")
        if not gui.IsWindowVisible(hwnd) or not gui.IsWindowEnabled(hwnd):
            raise RuntimeError("目标控件不可用")

    def _hit(self, root, point):
        import win32con as c
        import win32gui as gui

        hwnd = root
        while True:
            self._check_child(root, hwnd)
            x, y = gui.ScreenToClient(hwnd, point)
            _, _, w, h = gui.GetClientRect(hwnd)
            if not (0 <= x < w and 0 <= y < h):
                raise RuntimeError("后台输入仅限窗口客户区")
            child = gui.ChildWindowFromPointEx(hwnd, (x, y), c.CWP_SKIPINVISIBLE | c.CWP_SKIPTRANSPARENT)
            if not child or child == hwnd:
                return hwnd, (x, y)
            hwnd = child

    def _check_edit(self, root, hwnd):
        import win32con as c
        import win32gui as gui

        self._check_child(root, hwnd)
        protected = gui.GetWindowLong(hwnd, c.GWL_STYLE) & (c.ES_PASSWORD | c.ES_READONLY)
        if not native_edit(gui.GetClassName(hwnd)) or protected or gui.SendMessageTimeout(
            hwnd, c.EM_GETPASSWORDCHAR, 0, 0, c.SMTO_ABORTIFHUNG, CONTROL_TIMEOUT_MS
        )[1]:
            raise RuntimeError("后台输入需要可编辑的普通 Windows 文本框")

    def apply_control(self, cmd, hwnd, bounds):
        """Recheck the UIA helper's native child before addressing it directly."""
        import win32con as c
        import win32gui as gui

        root = self.checked_root()
        self._check_child(root, hwnd)
        if hwnd == root or gui.GetWindowRect(hwnd) != tuple(bounds):
            raise RuntimeError("控件已变化")
        if cmd.verb == "el_press" and gui.GetClassName(hwnd).lower() == "button":
            self._button(root, hwnd)
        elif cmd.verb == "el_focus":
            self._check_edit(root, hwnd)
            self.selected = hwnd
        elif cmd.verb == "el_type":
            self._check_edit(root, hwnd)
            _, ok = gui.SendMessageTimeout(
                hwnd, c.WM_SETTEXT, 0, cmd.args["text"], c.SMTO_ABORTIFHUNG, CONTROL_TIMEOUT_MS
            )
            if not ok or self._read_edit(root, hwnd) != cmd.args["text"]:
                raise RuntimeError("无法核验文本框更新")
            self.selected = hwnd
        else:
            raise RuntimeError("不支持此控件操作")

    # EM_CHARFROMPOS and EM_GETSEL use 16-bit offsets. Refuse larger
    # controls instead of silently truncating the target character index.
    MAX_EDIT = (1 << 16) - 2

    def _edit_message(self, root, hwnd, msg, wparam=0, lparam=0):
        import win32con as c
        import win32gui as gui

        self._check_edit(root, hwnd)
        return gui.SendMessageTimeout(hwnd, msg, wparam, lparam, c.SMTO_ABORTIFHUNG, CONTROL_TIMEOUT_MS)[1]

    def _length(self, root, hwnd):
        import win32con as c

        length = self._edit_message(root, hwnd, c.WM_GETTEXTLENGTH)
        if not 0 <= length <= self.MAX_EDIT:
            raise RuntimeError("文本框过大，无法精确选择")
        return length

    def _read_edit(self, root, hwnd):
        import ctypes
        import win32con as c

        size = self._length(root, hwnd)
        buffer = ctypes.create_unicode_buffer(size + 1)
        copied = self._edit_message(root, hwnd, c.WM_GETTEXT, size + 1, ctypes.addressof(buffer))
        if copied != size:
            raise RuntimeError("文本框内容已变化")
        return buffer.value

    def _select(self, root, hwnd, start, end):
        import win32con as c

        self._edit_message(root, hwnd, c.EM_SETSEL, start, end)
        if self._selection(root, hwnd) != (min(start, end), max(start, end)):
            raise RuntimeError("无法核验选区")
        self.selected = hwnd

    def _selection(self, root, hwnd):
        import win32api
        import win32con as c

        packed = self._edit_message(root, hwnd, c.EM_GETSEL)
        return win32api.LOWORD(packed), win32api.HIWORD(packed)

    # These exact editing commands have native equivalents. No global modifier keys.
    selection_keys = {frozenset(("control", "a"))} | {
        frozenset((*mods, key))
        for mods in (("control",), ("control", "shift"), ("shift",))
        for key in ("home", "end", "left", "right")
        if "control" in mods or key in ("left", "right")
    }

    def edit_snapshot(self, ref):
        import win32gui as gui

        root = self.checked_root()
        hwnd = ref.get("hwnd")
        self._check_edit(root, hwnd)
        if hwnd == root or gui.GetWindowRect(hwnd) != tuple(ref["bounds"]):
            raise RuntimeError("控件已变化")
        return self._read_edit(root, hwnd), self._selection(root, hwnd)

    def _edit(self, root, hwnd, keys, replacement, *, expected_state=None):
        import win32con as c

        original = self._read_edit(root, hwnd)
        start, end = self._selection(root, hwnd)
        if expected_state is not None and expected_state != (original, (start, end)):
            raise RuntimeError("选区已变化")
        if replacement is None:
            first, last = edit_range(original, start, end, keys)
        else:
            expected = original[:text_offset(original, start)] + replacement + original[text_offset(original, end):]
            if len(expected.encode("utf-16-le")) // 2 > self.MAX_EDIT:
                raise RuntimeError("插入后文本超出可核验的范围")
        if self._read_edit(root, hwnd) != original or self._selection(root, hwnd) != (start, end):
            raise RuntimeError("选区已变化")
        if replacement is None:
            self._select(root, hwnd, first, last)
        else:
            # EM_REPLACESEL preserves formatting outside the selection and supports Undo.
            self._edit_message(root, hwnd, c.EM_REPLACESEL, 1, replacement)
            if self._read_edit(root, hwnd) != expected:
                raise RuntimeError("未能核验插入结果，已停止")

    def special(self, cmd, mapping):
        """Handle a complete gesture atomically without posting modifier or mouse-down messages."""
        keys = frozenset(cmd.args.get("keys", ()))
        shortcut = cmd.verb == "press" and keys in self.selection_keys
        context = cmd.verb == "click" and cmd.args.get("button") == "right"
        if not shortcut and not context and cmd.verb not in ("double", "drag", "type"):
            return False
        import win32api
        import win32con as c
        import win32gui as gui

        root = self.checked_root()
        if shortcut or cmd.verb == "type":
            self._edit(root, self.selected, keys, cmd.args.get("text"))
            return True

        def locate(suffix):
            point = tuple(map(int, mapping.to_global(cmd.args["x" + suffix], cmd.args["y" + suffix])))
            hwnd, local = self._hit(root, point)
            return hwnd, local, point

        def offset(hwnd, local):
            # RichEdit's EM_CHARFROMPOS takes a POINTL pointer, not a packed coordinate.
            if gui.GetClassName(hwnd).lower() != "edit":
                raise RuntimeError("请用选区快捷键操作富文本框")
            value = self._edit_message(root, hwnd, c.EM_CHARFROMPOS, 0, win32api.MAKELONG(*local))
            return win32api.LOWORD(value)

        if cmd.verb == "drag":
            hwnd, start, _ = locate("1")
            other, end, _ = locate("2")
            if hwnd != other:
                raise RuntimeError("只允许在同一文本框内拖动选择")
            self._length(root, hwnd)
            self._select(root, hwnd, offset(hwnd, start), offset(hwnd, end))
            return True

        hwnd, local, point = locate("")
        if context:
            self.selected = None
            gui.PostMessage(hwnd, c.WM_CONTEXTMENU, hwnd, win32api.MAKELONG(*point))
            return True

        text = self._read_edit(root, hwnd)
        position = offset(hwnd, local)
        # Win32 indexes UTF-16 units. Split words, punctuation and whitespace
        # without converting every prefix repeatedly.
        start = 0
        for span in re.finditer(r"\w+|\s+|[^\w\s]+", text):
            end = start + len(span[0].encode("utf-16-le")) // 2
            if start <= position < end:
                if self._read_edit(root, hwnd) != text:
                    raise RuntimeError("文本框内容已变化")
                self._select(root, hwnd, start, end)
                return True
            start = end
        raise RuntimeError("此处没有可选择的文字")

    def _button(self, root, hwnd):
        import win32api
        import win32con as c
        import win32gui as gui

        # BM_CLICK generates WM_LBUTTONDOWN and steals focus too. Deliver the
        # Win32 notification to the verified parent, including auto-check state.
        parent = gui.GetParent(hwnd)
        self._check_child(root, parent)
        button_type_mask = 0xF  # BS_TYPEMASK
        kind = gui.GetWindowLong(hwnd, c.GWL_STYLE) & button_type_mask
        if kind in (c.BS_AUTOCHECKBOX, c.BS_AUTO3STATE):
            _, state = gui.SendMessageTimeout(hwnd, c.BM_GETCHECK, 0, 0, c.SMTO_ABORTIFHUNG, CONTROL_TIMEOUT_MS)
            states = 3 if kind == c.BS_AUTO3STATE else 2
            gui.SendMessageTimeout(
                hwnd, c.BM_SETCHECK, (state + 1) % states, 0, c.SMTO_ABORTIFHUNG, CONTROL_TIMEOUT_MS
            )
        elif kind not in (c.BS_PUSHBUTTON, c.BS_DEFPUSHBUTTON, c.BS_CHECKBOX):
            raise RuntimeError("此按钮类型不支持无焦点操作")
        command = win32api.MAKELONG(gui.GetDlgCtrlID(hwnd), c.BN_CLICKED)
        gui.PostMessage(parent, c.WM_COMMAND, command, hwnd)

    def post(self, event):
        import win32api
        import win32con as c
        import win32gui as gui

        from .act.windows import VK_NAMES, WHEEL_DELTA

        root = self.checked_root()
        if event.kind == "mouse_move":
            return  # movement only positions the companion
        if event.kind in {"mouse_down", "mouse_up", "scroll"}:
            point = int(event.x), int(event.y)
            hwnd, local = self._hit(root, point)
            if event.kind == "scroll":
                # WM_MOUSEHWHEEL is missing from the pinned win32con.
                for msg, delta in [(c.WM_MOUSEWHEEL, event.dy), (0x020E, -event.dx)]:
                    if delta:
                        gui.PostMessage(hwnd, msg, win32api.MAKELONG(0, delta * WHEEL_DELTA), win32api.MAKELONG(*point))
                return
            if event.kind == "mouse_down":
                self.selected = None
                self.pressed = hwnd
            else:
                if self.pressed != hwnd:
                    raise RuntimeError("点击期间控件已变化")
                self.pressed = None
                # WM_LBUTTONDOWN can activate the application. Use only
                # control contracts with explicit, non-pointer semantics.
                control = gui.GetClassName(hwnd).lower()
                if control == "edit":
                    self._check_edit(root, hwnd)
                    _, pos = gui.SendMessageTimeout(
                        hwnd, c.EM_CHARFROMPOS, 0, win32api.MAKELONG(*local), c.SMTO_ABORTIFHUNG, CONTROL_TIMEOUT_MS
                    )
                    caret = win32api.LOWORD(pos)
                    gui.PostMessage(hwnd, c.EM_SETSEL, caret, caret)
                    self.selected = hwnd
                elif control == "button":
                    self._button(root, hwnd)
                else:
                    raise RuntimeError("此控件不支持后台点击，已停止")
            return

        # Never guess where text goes. Only address a previously clicked,
        # writable standard Win32 Edit, where ES_PASSWORD has defined meaning.
        hwnd = self.selected
        self._check_edit(root, hwnd)
        if event.kind == "unicode":
            data = event.text.encode("utf-16-le")
            for i in range(0, len(data), 2):
                gui.PostMessage(hwnd, c.WM_CHAR, int.from_bytes(data[i : i + 2], "little"), 1)
        elif event.kind in {"key_down", "key_up"}:
            up = event.kind == "key_up"
            vk = VK_NAMES[event.key]
            scan = win32api.MapVirtualKey(vk, 0)
            flags = 1 | (scan << 16) | ((3 << 30) if up else 0)
            gui.PostMessage(hwnd, c.WM_KEYUP if up else c.WM_KEYDOWN, vk, flags)
        else:
            raise ValueError("Unsupported background event")
