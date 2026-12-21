"""Request-scoped Windows settings. No credentials are persisted here."""
from pathlib import Path
from urllib.parse import urlsplit

from .config import _is_loopback, split_spec


def address(value, secure, plain):
    if not isinstance(value, str) or not value or "\\" in value or any(c.isspace() for c in value):
        raise ValueError("地址格式错误")
    parts = urlsplit(value)
    if (not parts.hostname or parts.username is not None or parts.query or parts.fragment
            or parts.port == 0 or not value.isprintable()
            or not (parts.scheme == secure or parts.scheme == plain and _is_loopback(parts.hostname))):
        raise ValueError(f"请使用 {secure} 地址，不含凭据、查询或片段。明文仅限本机")
    return value.rstrip("/")


def brain_url(value):
    url = address(value, "wss", "ws")
    return url if urlsplit(url).path else url + "/v1/session"


def profile(cfg, data):
    if endpoint := data.get("endpoint"):
        vendor = "openai-compatible"
        if split_spec(cfg.provider)[0] != vendor:
            raise ValueError("自定义地址仅用于 openai-compatible:model")
        cfg.desktop_endpoint = address(endpoint, "https", "http")
        cfg.key_envs[vendor] = []
        cfg.base_url(vendor)


def process_name(window):
    import ctypes
    from ctypes import wintypes
    import win32api
    from .window_session import bind

    bind(window)
    handle = win32api.OpenProcess(0x1000, False, window.pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buf))
        if not ctypes.windll.kernel32.QueryFullProcessImageNameW(
                wintypes.HANDLE(int(handle)), 0, buf, ctypes.byref(size)):
            raise ctypes.WinError()
        bind(window)
        return Path(buf.value).name.casefold()
    finally:
        handle.Close()


def enforce(data, windows, *, drive=False, relaxed=False):
    policy = data.get("policy", {})
    if not isinstance(policy, dict) or any(type(policy.get(k, False)) is not bool
                                          for k in ("drive", "voice", "window", "strict", "foreground")):
        raise ValueError("隐私策略无效")
    excluded = policy.get("excluded", [])
    if not isinstance(excluded, list) or any(not isinstance(x, str) or not x.strip() for x in excluded):
        raise ValueError("隐私排除列表无效")
    if drive and not policy.get("drive", True):
        raise ValueError("隐私设置已关闭桌面操作")
    if policy.get("voice") and data.get("live_model"):
        raise ValueError("隐私设置只允许本地语音")
    if policy.get("strict") and relaxed:
        raise ValueError("隐私设置要求逐步确认，请关闭自动授权和智能核验")
    if data.get("mask") is True and drive and not windows:
        raise ValueError("隐私遮蔽仅限预演或指导")
    if (policy.get("window") or excluded and data.get("mask") is not True) and not windows:
        raise ValueError("隐私设置要求明确选择窗口，禁止整屏或进程共享")
    if (policy.get("window") or excluded) and (data.get("application_scope") or data.get("canvas")):
        raise ValueError("隐私设置要求明确选择窗口，禁止整屏或进程共享")
    names = {x.strip().casefold() for x in excluded}
    if names and any(process_name(w) in names for w in windows):
        raise ValueError("所选应用已被隐私设置排除")
    return names
