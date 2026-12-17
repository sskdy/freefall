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


class InputCaps(c.Structure):
    _fields_ = [
        ("manufacturer", w.WORD), ("product", w.WORD), ("version", w.DWORD),
        ("name", w.WCHAR * 32), ("formats", w.DWORD), ("channels", w.WORD), ("reserved", w.WORD),
    ]


def devices():
    mm = c.WinDLL("winmm")
    found = []
    for index in range(mm.waveInGetNumDevs()):
        caps = InputCaps()
        if not mm.waveInGetDevCapsW(index, c.byref(caps), c.sizeof(caps)):
            found.append(dict(index=index, name=caps.name))
    return found


def validate_device(device):
    if device is not None and not (
        isinstance(device, dict) and set(device) == {"index", "name"} and type(device["index"]) is int
        and 0 <= device["index"] < WAVE_MAPPER and isinstance(device["name"], str) and device["name"].strip()
    ):
        raise ValueError("麦克风设置无效")


def device_id(device, available):
    validate_device(device)
    if device is None:
        return WAVE_MAPPER
    if device not in available:
        raise ValueError("麦克风已变更，请重新选择设备")
    return device["index"]


async def microphone(device=None):
    mm = c.WinDLL("winmm")
    handle = w.HANDLE()
    fmt = Format(1, 1, RATE, RATE * 2, 2, 16, 0)
    buffers = [c.create_string_buffer(RATE * BLOCK_MS // 1000 * 2) for _ in range(BUFFERS)]
    headers = []
    size = c.sizeof(Header)
    index = device_id(device, devices() if device else [])
    check(mm.waveInOpen(c.byref(handle), w.UINT(index), c.byref(fmt), 0, 0, 0))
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
