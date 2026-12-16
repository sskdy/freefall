"""One isolated Windows window grabber. Never crop a desktop screenshot."""

from __future__ import annotations

import multiprocessing

from PIL import Image, ImageGrab

from .gate import downscale, fit_size

# PrintWindow depends on the application responding. Keep it out of the
# planner process, with at most one outstanding frame per desktop task.
FRAME_TIMEOUT = 2.0
MAX_OUTPUT_EDGE = 2560


def _capture(pipe, target):
    from .._win32 import ensure_dpi_aware

    ensure_dpi_aware()
    try:
        while True:
            edge = pipe.recv()
            hwnd = target.check()
            image = ImageGrab.grab(window=hwnd)
            target.check()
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

    def __init__(self, target):
        self.target = target
        self._closed = False
        ctx = multiprocessing.get_context("spawn")
        self.pipe, child = ctx.Pipe()
        self.process = ctx.Process(target=_capture, args=(child, target), daemon=True)
        self.process.start()
        child.close()

    def grab(self, display, max_edge):
        self.target.check()
        if self._closed or display != self.target.display:
            raise RuntimeError("窗口共享已失效")
        edge = min(max_edge, MAX_OUTPUT_EDGE)
        size = fit_size(display.width_pt, display.height_pt, edge)
        self.pipe.send(edge)
        if not self.pipe.poll(FRAME_TIMEOUT):
            self.close()
            raise RuntimeError("窗口未响应，已停止共享")
        data = self.pipe.recv_bytes(size[0] * size[1] * 3)
        if not data:
            raise RuntimeError(self.pipe.recv())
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
