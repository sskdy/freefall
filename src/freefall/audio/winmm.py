"""Native Windows microphone. Fixed PCM buffers stay alive until waveInReset."""

import asyncio
import ctypes as c
from ctypes import wintypes as w

RATE = 24_000  # LiveAgent consumes mono, signed PCM16 at 24 kHz
BLOCK_MS = 50
BUFFERS = 8  # 400 ms of scheduling headroom, no unbounded callback queue
WHDR_DONE = 1
WAVE_MAPPER = 0xFFFFFFFF


class Format(c.Structure):
    _pack_ = 1
    _fields_ = [
        ("tag", w.WORD), ("channels", w.WORD), ("rate", w.DWORD), ("byte_rate", w.DWORD),
        ("alignment", w.WORD), ("bits", w.WORD), ("extra", w.WORD),
    ]


class Header(c.Structure):
    _fields_ = [
        ("data", c.c_void_p), ("length", w.DWORD), ("recorded", w.DWORD), ("user", c.c_size_t),
        ("flags", w.DWORD), ("loops", w.DWORD), ("next", c.c_void_p), ("reserved", c.c_size_t),
    ]


def check(code):
    if code:
        raise RuntimeError(f"Windows 麦克风不可用，请检查设备和麦克风权限（MMRESULT {code}）")


async def microphone():
    mm = c.WinDLL("winmm")
    handle = w.HANDLE()
    fmt = Format(1, 1, RATE, RATE * 2, 2, 16, 0)
    buffers = [c.create_string_buffer(RATE * BLOCK_MS // 1000 * 2) for _ in range(BUFFERS)]
    headers = []
    size = c.sizeof(Header)
    check(mm.waveInOpen(c.byref(handle), w.UINT(WAVE_MAPPER), c.byref(fmt), 0, 0, 0))
    try:
        for buf in buffers:
            h = Header(c.addressof(buf), len(buf))
            check(mm.waveInPrepareHeader(handle, c.byref(h), size))
            headers.append(h)
            check(mm.waveInAddBuffer(handle, c.byref(h), size))
        check(mm.waveInStart(handle))
        while True:
            for h in headers:
                async with asyncio.timeout(3):
                    while not h.flags & WHDR_DONE:
                        await asyncio.sleep(BLOCK_MS / 4000)
                data = c.string_at(h.data, min(h.recorded, h.length))
                check(mm.waveInAddBuffer(handle, c.byref(h), size))
                if data:
                    yield data
    finally:
        mm.waveInReset(handle)
        for h in headers:
            mm.waveInUnprepareHeader(handle, c.byref(h), size)
        mm.waveInClose(handle)
