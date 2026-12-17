"""Read-only Windows client of the Freefall Brain wire protocol."""
import asyncio
import json
from contextlib import asynccontextmanager

from websockets.asyncio.client import connect

from .act.executor import ExecResult
from .brain.loop import RunResult
from .commands import Command, GUIDE_VERBS, SHOW_VERBS, parse_line
from .server.session import HEADER


# Limit network and UI work independently of the desktop capture rate.
FRAME_INTERVAL = 0.5
MAX_COMMANDS = 512
MAX_TEXT = 8192


class Direct(connect):
    def process_redirect(self, exc):
        return exc  # consent is bound to one destination


async def send(ws, kind, **data):
    await ws.send(json.dumps(dict(type=kind, data=data)))


@asynccontextmanager
async def connection(url, mode):
    async with Direct(url, proxy=None, open_timeout=8, close_timeout=2, max_size=1024**2) as ws:
        await send(ws, "session.create", platform="windows", modes=[mode], mode=mode,
                   displays=[dict(id=1)], app_notes=False)
        async with asyncio.timeout(10):
            reply = json.loads(await ws.recv())
        if reply["type"] != "session.created":
            raise ValueError("Brain 未确认会话")
        yield ws, reply["data"]["provider"]


async def probe(url):
    async with connection(url, "dry-run") as (_, provider):
        return str(provider)[:160]


async def run(args, brain, stop, seconds, ui):
    mode = "guide" if args.guide else "dry-run"
    async with asyncio.timeout(seconds), connection(args.brain_url, mode) as (ws, provider):
        ui.send(dict(type="connected", text=f"独立 Brain · {str(provider)[:160]}"))
        frame = await brain.ring.wait_first()
        if not frame or stop.stopped:
            return RunResult("stopped")
        seq = 1
        await ws.send(HEADER.pack(1, frame.t, seq) + frame.jpeg)
        await send(ws, "input.text.append", text=args.text)
        last = asyncio.get_running_loop().time()
        answer = ""
        seen = set()
        while not stop.stopped:
            now = asyncio.get_running_loop().time()
            if now - last >= FRAME_INTERVAL:
                frame = brain.ring.newest()
                if not frame:
                    return RunResult("stopped")
                seq += 1
                await ws.send(HEADER.pack(1, frame.t, seq) + frame.jpeg)
                last = now
            try:
                event = json.loads(await asyncio.wait_for(ws.recv(), 0.2))
            except TimeoutError:
                continue
            kind, data = event["type"], event["data"]
            if kind == "say":
                answer = str(data["text"])[:MAX_TEXT]
                ui.send(dict(type="action", text=answer, point=None, reply=True))
            elif kind == "error":
                return RunResult("error", error="独立 Brain 返回错误，请检查服务端模型配置")
            elif kind == "confirm.request":
                await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=False)
            elif kind == "computer.commands":
                for item in data["cmds"]:
                    token, line = item["cmd_id"], item["line"]
                    if (item["mode"] != mode or token in seen or len(seen) >= MAX_COMMANDS or len(line) > MAX_TEXT
                            or not 1 <= item["frame_seq"] <= seq or len(line.splitlines()) != 1):
                        raise ValueError("Brain 指令无效")
                    seen.add(token)
                    cmd = parse_line(line, width=frame.width, height=frame.height)
                    if not isinstance(cmd, Command) or (mode == "guide" and cmd.verb not in GUIDE_VERBS):
                        raise ValueError("Brain 指令超出授权")
                    # Never forward remote lines to an executor, even for dry-run.
                    if cmd.verb in SHOW_VERBS:
                        ui.action(ExecResult(cmd), frame)
                    elif cmd.verb != "say":
                        ui.preview(cmd, frame)
                        if cmd.verb == "done":
                            answer = cmd.args.get("text") or answer
                        ui.send(dict(type="action", text=line, point=None, reply=False))
                    await send(ws, "computer.command.results", results=[dict(cmd_id=token, ok=True)])
            elif kind == "task.updated" and data.get("origin") == "user":
                if data["state"] in ("done", "stopped"):
                    return RunResult(data["state"], answer)
        return RunResult("stopped")
