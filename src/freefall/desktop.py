"""One local desktop request per process. UTF-8 JSON lines over inherited pipes only."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import sys
from pathlib import Path

from . import draw
from .act.events import HeldState, plan_events
from .act.executor import ExecResult
from .act.mapping import Mapping
from .cli import DEFAULT_PING_MODELS, _config_from_args, _run_async, build_parser
from .commands import POINTER, describe_command
from .config import load_config, split_spec
from .desktop_keys import update_key, use_key
from .providers import VENDORS
from .redact import redact
from .window_session import WindowId

# Bound both sides of the pipe even if a client forgets the line terminator.
MAX_LINE = 65536
DEMO = "fake:demo"


def prepare(data):
    if not isinstance(data, dict):
        raise ValueError("Expected a task")
    text = data.get("text")
    live = data.get("live", False)
    guide = data.get("guide", False)
    background = data.get("background", False)
    window = WindowId.parse(data["window"]) if data.get("window") is not None else None
    private = window is not None
    if data.get("private", private) is not private:
        raise ValueError("共享范围与窗口选择不一致")
    if not isinstance(background, bool) or (background and (window is None or live or guide)):
        raise ValueError("后台操作需要选择一个窗口")
    if window and live:
        raise ValueError("单窗口共享不能使用全局控制，请选择后台模式")
    if not isinstance(guide, bool) or (guide and live):
        raise ValueError("Guide never controls the computer")
    spec = data.get("provider", DEMO)
    if not isinstance(text, str) or not text.strip() or not isinstance(live, bool):
        raise ValueError("Expected task text and a boolean live flag")
    if not isinstance(spec, str) or split_spec(spec)[0] not in VENDORS:
        raise ValueError("Use vendor:model")
    scripted = split_spec(spec)[0] == "fake"
    if scripted and (live or guide or background or spec != DEMO):
        raise ValueError("Demo is available only in preview")
    live = live or background
    args = build_parser().parse_args(["run", "--live" if live else "--dry-run"])
    args.provider, args.text, args.decider = spec.strip(), text.strip(), "local"
    args.guide = guide
    args.window = window
    args.background = background
    args.quiet = True
    cfg = _config_from_args(args)
    cfg.dry_run = not live
    cfg.confirmations = True
    cfg.risk_check = "mutating"
    if live:
        # With no UIA element table the local decider cannot identify what
        # a pixel click targets. Ask on the entire risk score range [0, 1].
        cfg.risk_threshold = 0.0
        cfg.risk_fast_path = False
    cfg.runs_dir = str(Path(cfg.data_dir) / "runs")
    return args, cfg


class Desktop:
    def __init__(self, send):
        self.send = send
        self.pending = None
        self.task = None
        self.switch = None

    def bind(self, switch):
        self.switch = switch

    def stop(self):
        if self.switch:
            self.switch.trigger("Desktop stopped")
        if self.task and not self.task.done():
            self.task.cancel()

    def receive(self, message):
        if not isinstance(message, dict) or message.get("stop") is True:
            self.stop()
        elif self.pending:
            token, answer = self.pending
            if message.get("id") == token and not answer.done():
                answer.set_result(message.get("allow") is True)

    async def ask(self, prompt, timeout=60, *, action=False):
        token = secrets.token_hex(16)
        answer = asyncio.get_running_loop().create_future()
        self.pending = token, answer
        try:
            self.send({"type": "confirm", "text": prompt, "id": token, "action": action})
            return await asyncio.wait_for(answer, timeout)
        except TimeoutError:
            return False
        finally:
            self.pending = None
            self.send({"type": "dismiss", "id": token})

    async def confirm(self, cmd, verdict):
        return await self.ask(f"{describe_command(cmd)}\n{verdict.reason}", action=True)

    @staticmethod
    def _point(events):
        target = next((e for e in reversed(events) if e.x is not None and e.y is not None), None)
        return [target.x, target.y] if target else None

    def preview(self, cmd, frame):
        if cmd.verb in POINTER:
            point = self._point(plan_events(cmd, Mapping.for_frame(frame), HeldState()))
            if point:
                self.send({"type": "target", "point": point})

    def action(self, result: ExecResult, frame=None):
        cmd = result.command
        if frame and not result.error and (cmd.verb == "point_at" or draw.is_legacy(cmd)):
            self.mark(cmd, Mapping.for_frame(frame))
            return
        point = None if result.error else self._point(result.events)
        reply = not result.error and cmd.verb in {"say", "answer", "el_answer"}
        text = cmd.args["text"] if reply else cmd.verb
        self.send({"type": "action", "text": result.error or text, "point": point, "reply": reply})

    def mark(self, cmd, mapping):
        a = cmd.args
        if cmd.verb == "point_at":
            point = mapping.to_global(a["x"], a["y"])
            self.send({"type": "action", "text": a.get("label") or "↖", "point": list(point)})
            return

        def local(x, y):
            gx, gy = mapping.to_global(x, y)
            return gx - mapping.origin_x, gy - mapping.origin_y

        geometry = []
        if cmd.verb == "arrow":
            geometry = [*local(a["x1"], a["y1"]), *local(a["x2"], a["y2"])]
        elif cmd.verb == "highlight":
            geometry = [*local(a["x"], a["y"]), *mapping.scale_delta(a["w"], a["h"])]
        elif cmd.verb == "circle":
            geometry = [*local(a["x"], a["y"]), *mapping.scale_delta(a["r"], a["r"])]
        bounds = [mapping.origin_x, mapping.origin_y, mapping.width_pt, mapping.height_pt]
        self.send({"type": "mark", "shape": cmd.verb, "geometry": geometry, "bounds": bounds})

    def status(self, text):
        self.send({"type": "status", "text": text[:2048]})

    def finish(self, result):
        self.send({"type": "result", "status": result.status, "text": result.error or result.summary or ""})

    async def run(self, data):
        args, cfg = prepare(data)
        use_key(cfg, data.get("key"), saved=data.get("saved") is True)
        prompt = "允许在选定窗口中后台操作？" if args.background else "允许本次任务控制鼠标和键盘？"
        if args.live and not await self.ask(f"{cfg.provider} · {prompt}\n{args.text}"):
            self.send({"type": "cancelled"})
            return 1
        if args.window is None:
            return await _run_async(args, cfg, desktop=self)

        from .capture.window_win import WindowCapture
        from .window_session import bind

        args.capture = WindowCapture(bind(args.window))
        try:
            return await _run_async(args, cfg, desktop=self)
        finally:
            args.capture.close()


async def messages(fd):
    """Read only available bytes. A blocked stdin reader can deadlock the
    worker's exit while its parent waits for it with the pipe still open."""
    import _winapi
    import msvcrt

    handle = msvcrt.get_osfhandle(fd)
    pending = bytearray()
    while True:
        try:
            available, _ = _winapi.PeekNamedPipe(handle, 0)
            if not available:
                await asyncio.sleep(0.04)
                continue
            chunk = os.read(fd, min(available, MAX_LINE))
        except OSError:
            return
        if not chunk:
            return
        pending.extend(chunk)
        while (end := pending.find(b"\n")) >= 0:
            if end >= MAX_LINE:
                raise ValueError("Desktop message too long")
            yield json.loads(pending[:end])
            del pending[: end + 1]
        if len(pending) >= MAX_LINE:
            raise ValueError("Desktop message too long")


async def session(ui, fd):
    source = messages(fd)
    first = await anext(source, None)
    if first is None:
        return 1
    if isinstance(first, dict) and "credential" in first:
        cfg = load_config(overrides={"provider": first["provider"]})
        update_key(cfg, first["credential"], first.get("key"))
        ui.send({"type": "credential"})
        return 0

    async def controls():
        try:
            async for message in source:
                ui.receive(message)
        except ValueError:
            pass
        ui.stop()  # EOF, malformed input or the app closing

    ui.task = asyncio.current_task()
    reader = asyncio.create_task(controls())
    try:
        return await ui.run(first)
    except asyncio.CancelledError:
        ui.send({"type": "cancelled"})
        return 1
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)


def main():
    channel = sys.stdout
    sys.stdout = sys.stderr  # never interpret a provider's console output as UI events

    def send(event):
        print(json.dumps(event, allow_nan=False), file=channel, flush=True)

    try:
        if sys.argv[1:] == ["--windows"]:
            from .window_session import choices

            send({"type": "windows", "options": choices()})
            return 0
        if sys.argv[1:] == ["--models"]:
            defaults = [DEMO, load_config().provider, *DEFAULT_PING_MODELS.values()]
            send({"type": "models", "options": list(dict.fromkeys(defaults))})
            return 0
        return asyncio.run(session(Desktop(send), sys.stdin.fileno()))
    except Exception as exc:
        send({"type": "error", "text": redact(str(exc))[:1024]})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
