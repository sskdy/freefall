"""Suspend a window command without blocking capture, cancellation or the UI pipe."""

import asyncio


def foreground_window():
    import win32gui

    return win32gui.GetForegroundWindow()


class WindowFocus:
    # Only poll while a command is pending. The capture thread still validates
    # process identity, geometry and window loss while we wait.
    poll_seconds = 0.1

    def __init__(self, snapshot, switch, timeout, current=foreground_window):
        self.snapshot = snapshot
        self.switch = switch
        self.timeout = timeout
        self.current = current

    def active(self, target):
        return not self.switch.stopped and self.current() == target.identity.hwnd

    async def wait(self):
        target, revision = self.snapshot()
        deadline = asyncio.get_running_loop().time() + self.timeout
        while not self.switch.stopped:
            if self.snapshot() != (target, revision):
                return False
            if asyncio.get_running_loop().time() >= deadline:
                self.switch.trigger("等待切回目标窗口超时")
                return False
            if self.active(target):
                return True
            await asyncio.sleep(self.poll_seconds)
        return False
