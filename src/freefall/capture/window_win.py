"""One isolated Windows window grabber. Never crop a desktop screenshot."""

from __future__ import annotations

import ctypes as ct
import multiprocessing
import struct
from contextlib import ExitStack
from functools import cache

from PIL import Image

from .gate import downscale, fit_size

# PrintWindow depends on the application responding. Keep it out of the
# planner process, with at most one outstanding frame per desktop task.
FRAME_TIMEOUT = 2.0
MAX_OUTPUT_EDGE = 2560
PW_RENDERFULLCONTENT = 0x00000002
BITMAPINFOHEADER = struct.Struct("<IiiHHIIiiII")


@cache
def _render_api():
    """Bind pointer-sized GDI handles once in the capture process."""
    from ctypes import wintypes as wt

    gdi = ct.WinDLL("gdi32", use_last_error=True)
    user = ct.WinDLL("user32", use_last_error=True)
    gdi.CreateCompatibleDC.argtypes = [wt.HDC]
    gdi.CreateCompatibleDC.restype = wt.HDC
    gdi.CreateDIBSection.argtypes = [
        wt.HDC, ct.c_void_p, wt.UINT, ct.POINTER(ct.c_void_p), wt.HANDLE, wt.DWORD
    ]
    gdi.CreateDIBSection.restype = wt.HBITMAP
    gdi.SelectObject.argtypes = [wt.HDC, wt.HANDLE]
    gdi.SelectObject.restype = wt.HANDLE
    gdi.DeleteObject.argtypes = [wt.HANDLE]
    gdi.DeleteDC.argtypes = [wt.HDC]
    user.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
    return gdi, user


def _render_window(target):
    """Render only the selected HWND, including its non-client area.

    UIA, annotations and input all use GetWindowRect coordinates. Pillow's
    window grab can omit the frame and cannot request composited content.
    """
    gdi, user = _render_api()
    d = target.display
    width, height = d.width_pt, d.height_pt
    # BITMAPINFOHEADER, negative height for top-down 32-bit BI_RGB rows.
    header = BITMAPINFOHEADER.pack(BITMAPINFOHEADER.size, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
    pixels = ct.c_void_p()
    with ExitStack() as cleanup:
        dc = gdi.CreateCompatibleDC(None)
        if not dc:
            raise ct.WinError(ct.get_last_error())
        cleanup.callback(gdi.DeleteDC, dc)
        bitmap = gdi.CreateDIBSection(dc, header, 0, ct.byref(pixels), None, 0)
        if not bitmap:
            raise ct.WinError(ct.get_last_error())
        cleanup.callback(gdi.DeleteObject, bitmap)
        previous = gdi.SelectObject(dc, bitmap)
        if not previous:
            raise ct.WinError(ct.get_last_error())
        cleanup.callback(gdi.SelectObject, dc, previous)
        length = width * height * 4
        ct.memset(pixels, 0, length)
        # PW_RENDERFULLCONTENT requests GPU-composited content. Never fall
        # back to copying pixels from the potentially occluded desktop.
        if not user.PrintWindow(target.identity.hwnd, dc, PW_RENDERFULLCONTENT):
            raise RuntimeError("目标窗口不支持独立捕获")
        gdi.GdiFlush()
        data = (ct.c_ubyte * length).from_address(pixels.value)
        return Image.frombytes("RGB", (width, height), data, "raw", "BGRX")


def _capture(pipe, root, application):
    from ..window_session import same_application
    from .._win32 import ensure_dpi_aware

    ensure_dpi_aware()
    try:
        while True:
            edge, target = pipe.recv()
            if not same_application(root.identity, target.identity) or (
                not application and target.identity != root.identity
            ):
                raise RuntimeError("窗口不在授权范围内")
            try:
                stable = target.refreshed() == target
                if stable:
                    image = _render_window(target)
                    stable = target.refreshed() == target
            except Exception:
                if not application or target.identity == root.identity:
                    raise
                # A dialog can disappear between the request and PrintWindow.
                try:
                    target.refreshed()
                except Exception:
                    stable = False
                else:
                    raise
            if not stable:
                pipe.send_bytes(b"")
                pipe.send(None)
                continue
            d = target.display
            if image.size != (d.width_pt, d.height_pt):
                raise RuntimeError("窗口截图与预期大小不符")
            frame = downscale(image, edge).convert("RGB")
            if not frame.getbbox():
                raise RuntimeError("窗口返回空白图像，可能不支持单窗口捕获")
            pipe.send_bytes(frame.tobytes())
            del image, frame
    except (EOFError, BrokenPipeError):
        pass
    except Exception as exc:
        pipe.send_bytes(b"")
        pipe.send(str(exc))
    finally:
        pipe.close()


class WindowCapture:
    name = "window"

    def __init__(self, target, *, application=False):
        self.application = application
        self.root = self.target = target
        self.revision = 0
        self._closed = False
        ctx = multiprocessing.get_context("spawn")
        self.pipe, child = ctx.Pipe()
        self.process = ctx.Process(target=_capture, args=(child, target, application), daemon=True)
        self.process.start()
        child.close()

    def resolve(self):
        if self.application:
            from ..window_session import application_target

            return application_target(self.root, self.target)
        return self.target.refreshed()

    def validate_scope(self, expected):
        if self.target != expected or self.resolve() != expected:
            raise RuntimeError("stale_target")

    def grab_current(self, max_edge):
        """Pair a stable frame with its exact screen placement. Skip mid-drag samples."""
        current = self.resolve()
        if self.target.identity != current.identity:
            self.revision += 1
        self.target = current
        display = self.target.display
        image = self.grab(display, max_edge, follow=True)
        return image, display

    def grab(self, display, max_edge, *, follow=False):
        if not follow:
            self.target.check()
        if self._closed or display != self.target.display:
            raise RuntimeError("窗口共享已失效")
        edge = min(max_edge, MAX_OUTPUT_EDGE)
        size = fit_size(display.width_pt, display.height_pt, edge)
        self.pipe.send((edge, self.target))
        if not self.pipe.poll(FRAME_TIMEOUT):
            self.close()
            raise RuntimeError("窗口未响应，已停止共享")
        data = self.pipe.recv_bytes(size[0] * size[1] * 3)
        if not data:
            reason = self.pipe.recv()
            if follow and reason is None:
                return None
            raise RuntimeError(reason or "窗口已变化")
        if follow and self.resolve() != self.target:
            return None
        if not follow:
            self.target.check()
        return Image.frombytes("RGB", size, data)

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.pipe.close()
        self.process.join(timeout=0.2)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join(timeout=0.5)
        self.process.close()
