"""Bounded Windows capture scopes shared by the local preview and planner."""
import base64
import math

from PIL import Image

from .capture.gate import downscale, encode_jpeg, fit_size
from .desktop_center import process_name
from .window_session import MAX_WINDOWS, WindowTarget, bind, identity, same_application


def redact_frame(image, display, boxes):
    sx, sy = image.width / display.width_pt, image.height / display.height_pt
    for x, y, right, bottom in boxes:
        left = max(0, math.floor((x - display.x) * sx))
        top = max(0, math.floor((y - display.y) * sy))
        end = min(image.width, math.ceil((right - display.x) * sx))
        low = min(image.height, math.ceil((bottom - display.y) * sy))
        if end > left and low > top:
            image.paste("black", (left, top, end, low))


def visible_windows():
    import win32gui as gui
    from ._win32 import ensure_dpi_aware

    ensure_dpi_aware()
    windows = []

    def visit(hwnd, _):
        if gui.IsWindowVisible(hwnd) and not gui.IsIconic(hwnd):
            box = gui.GetWindowRect(hwnd)
            if box[2] > box[0] and box[3] > box[1]:
                windows.append((hwnd, box))
        return True

    gui.EnumWindows(visit, None)
    return windows


def private_rects(names):
    import pywintypes

    boxes = []
    for hwnd, bounds in visible_windows():
        try:
            if process_name(identity(hwnd)) not in names:
                continue
        except (pywintypes.error, RuntimeError, OSError):
            pass  # Unknown ownership: mask instead of exposing pixels.
        boxes.append(bounds)
    return tuple(boxes)


class FilteredCapture:
    name = "masked-screen"

    def __init__(self, source, snapshot):
        self.source, self.snapshot = source, snapshot

    def grab(self, display, max_edge):
        before = self.snapshot()
        full = max(display.width_pt, display.height_pt)
        image = self.source.grab(display, full)
        if self.snapshot() != before:
            raise RuntimeError("敏感窗口已变化，已停止共享")
        redact_frame(image, display, before)
        return downscale(image, max_edge)


def screen(args, cfg):
    from .capture.backends import make_backend
    from .capture.displays import list_displays, pick_display

    if args.screen_index:
        devices = list_displays()
        if args.screen_index > len(devices):
            raise ValueError("显示器已断开，请重新选择")
        display = devices[args.screen_index - 1]
    else:
        display = pick_display(cfg.display)
    backend = make_backend(args.capture_backend, cfg.exclude_bundle_ids)
    if args.excluded:
        backend = FilteredCapture(backend, lambda: private_rects(args.excluded))
    return backend, display


def siblings(root):
    import win32process

    root = root.refreshed()
    targets = []
    for hwnd, bounds in visible_windows():
        if win32process.GetWindowThreadProcessId(hwnd)[1] != root.identity.pid:
            continue
        target = bind(identity(hwnd))
        if same_application(root.identity, target.identity):
            targets.append(target)
        if len(targets) >= MAX_WINDOWS:
            break
    if root not in targets:
        targets = targets[:MAX_WINDOWS - 1] + [root]
    return targets


def canvas(targets, root):
    left, top, right, bottom = zip(*(t.bounds for t in targets))
    return WindowTarget(root.identity, (min(left), min(top), max(right), max(bottom)))


class ApplicationCapture:
    """Read-only application composite. Never sample the desktop behind the windows."""
    name = "application-canvas"

    def __init__(self, target):
        from .capture.window_win import WindowCapture

        self.root = self.target = target
        self.source = WindowCapture(target, application=True)

    def grab_current(self, max_edge):
        from .capture.window_win import MAX_OUTPUT_EDGE

        targets = siblings(self.root)
        self.target = canvas(targets, self.root)
        d = self.target.display
        edge = min(max_edge, MAX_OUTPUT_EDGE)
        image = Image.new("RGB", fit_size(d.width_pt, d.height_pt, edge))
        sx, sy = image.width / d.width_pt, image.height / d.height_pt
        for part in reversed(targets):
            self.source.target = part
            tile = self.source.grab(part.display, edge)
            x, y, r, b = part.bounds
            size = max(1, round((r-x)*sx)), max(1, round((b-y)*sy))
            image.paste(tile.resize(size), (round((x-d.x)*sx), round((y-d.y)*sy)))
        if siblings(self.root) != targets:
            return None, d
        return image, d

    def close(self):
        self.source.close()


def preview(data):
    from .capture.window_win import WindowCapture
    from .desktop import prepare

    args, cfg = prepare(dict(text="preview", private=data.get("window") is not None, window=data.get("window"),
                             policy=data.get("policy", {}), canvas=data.get("canvas", False),
                             screen_index=data.get("screen_index", 0), mask=data.get("mask", False)))
    edge = 720
    if args.window:
        capture = (ApplicationCapture if args.canvas else WindowCapture)(bind(args.window))
        try:
            image, _ = capture.grab_current(edge)
        finally:
            capture.close()
    else:
        capture, display = screen(args, cfg)
        image = capture.grab(display, edge)
    if image is None:
        raise RuntimeError("窗口正在变化，请重试")
    return base64.b64encode(encode_jpeg(image, 80)).decode("ascii")
