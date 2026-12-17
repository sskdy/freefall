"""Read-only overview for Live. The active window's ring remains the only input surface."""

import asyncio
import time
from dataclasses import replace
from io import BytesIO

from PIL import Image, ImageDraw

from .capture.gate import encode_jpeg
from .capture.window_win import WindowCapture
from .live.agent import diff_box
from .window_session import MAX_WINDOWS

# One column alongside the active window. Never capture a desktop bounding box.
PREVIEW_WIDTH = 384
ROW_HEIGHT = 240
LABEL_HEIGHT = 24
MIN_SCAN_INTERVAL = 1.0  # At most one full set of PrintWindow requests per second.


def compose(frame, active, previews):
    if not 1 <= len(previews) <= MAX_WINDOWS - 1:
        raise ValueError("无效的协作窗口数量")
    size = frame.width + PREVIEW_WIDTH, max(frame.height, ROW_HEIGHT * len(previews))
    canvas = Image.new("RGB", size, "#17202b")
    with Image.open(BytesIO(frame.jpeg)) as original:
        canvas.paste(original, (0, 0))
    draw = ImageDraw.Draw(canvas)
    for row, (number, image) in enumerate(previews):
        top = row * ROW_HEIGHT
        draw.text((frame.width + 8, top + 4), f"Window {number}  |  preview only  |  active: {active}", fill="white")
        image.thumbnail((PREVIEW_WIDTH, ROW_HEIGHT - LABEL_HEIGHT))
        canvas.paste(image, (frame.width + (PREVIEW_WIDTH - image.width) // 2, top + LABEL_HEIGHT))
    return replace(frame, jpeg=encode_jpeg(canvas), width=size[0], height=size[1])


class Workspace:
    """One bounded scan at a time. Only initially approved windows can be thumbnails."""

    def __init__(self, targets):
        if not 2 <= len(targets) <= MAX_WINDOWS:
            raise ValueError("需要多个已授权窗口")
        self.targets = tuple(targets)
        self.sources = {}

    def close(self):
        while self.sources:
            self.sources.popitem()[1].close()

    def snapshot(self, frame, active, previous, force):
        if active in self.sources:
            self.sources.pop(active).close()
        previews = []
        for index, target in enumerate(self.targets, 1):
            if index == active:
                continue
            if index not in self.sources:
                self.sources[index] = WindowCapture(target.refreshed())
            image, _ = self.sources[index].grab_current(PREVIEW_WIDTH)
            if image is None:
                return None, previous  # A moving window invalidates the overview.
            previews.append((index, image))
        result = compose(frame, active, previews)
        with Image.open(BytesIO(result.jpeg)) as image:
            current = image.convert("RGB")
        if not force and diff_box(previous, current)[1] is None:
            return None, previous
        return result, current

    async def pump(self, agent):
        stream = agent.s
        previous = last_ring = None
        sent = scanned = -float("inf")
        scan = None
        try:
            while True:
                # Poll static partner windows even when the main capture is change-gated.
                # Keep the rate budget across window switches, including
                # interrupted scans whose results must be discarded.
                deadline = max(scanned + MIN_SCAN_INTERVAL, sent + agent.frame_gap())
                while time.monotonic() < deadline:
                    await asyncio.sleep(0.1)
                    deadline = max(scanned + MIN_SCAN_INTERVAL, sent + agent.frame_gap())
                ring, number = stream.ring, stream.ui.active_window
                frame = ring.newest()
                if frame is None:
                    await asyncio.sleep(0.1)
                    continue
                scanned = time.monotonic()
                force = agent.refresh_frame or ring is not last_ring or scanned - sent >= agent.keepalive_s
                agent.refresh_frame = False
                scan = asyncio.create_task(asyncio.to_thread(self.snapshot, frame, number, previous, force))
                result, image = await asyncio.shield(scan)
                if stream.closing:
                    return
                if ring is not stream.ring:
                    continue
                if result and await agent.backend.send_frame(result):
                    agent.metrics.frames_sent += 1
                    sent, previous, last_ring = time.monotonic(), image, ring
                else:
                    agent.metrics.frames_skipped += 1
                    agent.refresh_frame |= force
        finally:
            # PrintWindow runs in a timeout-bounded subprocess. Don't race pipe
            # teardown against a grab still running on the worker thread.
            if scan and not scan.done():
                await asyncio.gather(scan, return_exceptions=True)
            await asyncio.to_thread(self.close)
