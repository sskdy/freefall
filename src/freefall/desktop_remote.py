"""Windows client of the Freefall Brain wire protocol."""
import asyncio
import json
import time
from contextlib import asynccontextmanager, aclosing

from websockets.asyncio.client import connect

from .act.executor import ExecResult, INPUT_VERBS
from .audio.vad import input_level
from .audio.winmm import Player, microphone
from .brain.loop import RunResult
from .commands import Command, ELEMENT_VERBS, ELEMENT_REF_VERBS, GUIDE_VERBS, SHOW_VERBS, parse_line
from .desktop_health import TransportLost
from .desktop_live import LiveBrain
from .safety import Verdict
from .server.session import HEADER, MAX_MEMORY_CHARS


# Limit network and UI work independently of the desktop capture rate.
FRAME_INTERVAL = 0.5
MAX_COMMANDS = 512
MAX_TEXT = 8192


def unchanged(before, after):
    return (before is not None and after is not None and before.display == after.display
            and before.meta.get("revision") == after.meta.get("revision") and before.jpeg == after.jpeg)


class RemoteBrain(LiveBrain):
    async def remote_confirm(self, ui, summary):
        # As for terminal confirmation, only keys during this prompt are answers.
        self._asked_t = time.monotonic()
        self._answering = True
        try:
            return await ui.ask("独立 Brain 请求以下操作，执行前仍需本机确认。\n" + summary, action=True)
        finally:
            self._answering = False
            self._answered_t = time.monotonic()

    async def _finalize(self, cmd, assessed, frame=None):
        if cmd.verb in INPUT_VERBS | ELEMENT_VERBS:
            if frame is None or frame is not self.ring.newest():
                return Verdict("deny", "远程目标已变化")
            if assessed.action == "allow":
                assessed = Verdict("confirm", "独立 Brain 操作需本机逐项确认")
        result = await super()._finalize(cmd, assessed, frame)
        if cmd.verb in INPUT_VERBS | ELEMENT_VERBS and result.action == "allow":
            if self.interrupted.is_set() or not unchanged(frame, self.ring.newest()):
                return Verdict("deny", "确认期间目标已变化或被接管")
        return result


class Direct(connect):
    def process_redirect(self, exc):
        return exc  # consent is bound to one destination


async def send(ws, kind, **data):
    await ws.send(json.dumps(dict(type=kind, data=data)))


@asynccontextmanager
async def connection(url, mode, *, private=False, capabilities=()):
    async with Direct(url, proxy=None, open_timeout=8, close_timeout=2, max_size=1024**2) as ws:
        await send(ws, "session.create", platform="windows", modes=[mode], mode=mode,
                   capabilities=capabilities, drive_consent=mode == "drive", target_app="Windows window" if private else None,
                   capture="app" if private else "screen", displays=[dict(id=1)], app_notes=False)
        async with asyncio.timeout(10):
            reply = json.loads(await ws.recv())
        if reply["type"] != "session.created":
            raise ValueError("Brain 未确认会话")
        yield ws, reply["data"]["provider"]


async def probe(url):
    async with connection(url, "dry-run") as (_, provider):
        return str(provider)[:160]


async def dispatch(item, mode, brain, ui, sent, seen):
    """Bind every input to the last unchanged frame and the original UIA table."""
    token, line = item["cmd_id"], item["line"]
    if (item["mode"] != mode or not isinstance(token, str) or not token or token in seen
            or len(seen) >= MAX_COMMANDS or not isinstance(line, str) or len(line) > MAX_TEXT
            or len(line.splitlines()) != 1 or not line.isprintable()):
        raise ValueError("Brain 指令无效")
    seen.add(token)
    frame = brain.ring.newest()
    seq = item["frame_seq"]
    if not frame or type(seq) is not int or seq < 1:
        return False
    table = ui.controls.for_frame(frame.width, frame.height) if ui.controls else None
    cmd = parse_line(line, width=frame.width, height=frame.height, elements=table)
    if not isinstance(cmd, Command) or (mode == "guide" and cmd.verb not in GUIDE_VERBS):
        raise ValueError("Brain 指令超出授权")
    if cmd.verb in ELEMENT_REF_VERBS:
        if table is None or item.get("element") != dict(table=table.table, n=cmd.args.get("el")):
            return False
    if cmd.verb in SHOW_VERBS:
        ui.action(ExecResult(cmd), frame)
    elif mode in ("drive", "background") and cmd.verb in INPUT_VERBS | ELEMENT_VERBS:
        # Never run open/copy, system actions, or held input across remote requests.
        if not unchanged(sent.get(seq), frame) or cmd.verb in ("hold", "release") or brain.interrupted.is_set():
            return False
        if cmd.verb == "wait":
            return True
        await brain.raw([line])
        return bool(brain.timings[-1].extra.get("injected"))
    elif cmd.verb not in GUIDE_VERBS and mode != "dry-run":
        return False
    elif cmd.verb != "say":
        ui.preview(cmd, frame)
        ui.send(dict(type="action", text=line, point=None, reply=False))
    return True


async def pump_audio(ws, ui, stop):
    clock = asyncio.get_running_loop()
    meter = seq = 0
    async with aclosing(microphone(ui.microphone) if ui.microphone else microphone()) as chunks:
        async for pcm in chunks:
            if stop.stopped:
                return
            now = clock.time()
            seq += 1
            async with asyncio.timeout(2):
                await ws.send(HEADER.pack(2, now, seq) + pcm)
            if now >= meter:
                ui.send(dict(type="level", value=input_level(pcm)))
                meter = now + 0.1
    raise TransportLost("麦克风流已结束")


async def run(args, brain, stop, seconds, ui):
    deadline = asyncio.timeout(seconds)
    try:
        async with deadline:
            return await session(args, brain, stop, ui)
    except TimeoutError:
        if not deadline.expired():
            raise
        return RunResult("timeout")


async def session(args, brain, stop, ui):
    mode = ui.session.mode
    capabilities = ["draw"] if args.draw else []
    if args.draw_visible:
        capabilities.append("draw.visible")
    async with connection(
        args.brain_url, mode, private=bool(args.window), capabilities=capabilities
    ) as (ws, provider):
        ui.send(dict(type="connected", text=f"独立 Brain · {str(provider)[:160]}"))
        if not await brain.ring.wait_first() or stop.stopped:
            return RunResult("stopped")
        context = ui.session_hint(MAX_MEMORY_CHARS)
        if context:
            await send(ws, "memory.set", text=context)
        return await exchange(ws, args, mode, brain, stop, ui)


async def exchange(ws, args, mode, brain, stop, ui):
    clock = asyncio.get_running_loop()
    last = seq = 0
    sent, seen = {}, set()
    mic = player = pending = None
    fresh_speech = not args.realtime

    async def command(kind, data):
        if kind == "confirm.request":
            approved = args.live and fresh_speech and await brain.remote_confirm(ui, str(data.get("summary", ""))[:MAX_TEXT])
            await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=bool(approved))
            return True
        for item in data["cmds"]:
            if stop.stopped:
                return False
            ok = (not args.live or fresh_speech) and await dispatch(item, mode, brain, ui, sent, seen)
            await send(ws, "computer.command.results", results=[dict(cmd_id=item["cmd_id"], ok=ok)])
            if not ok:
                return False
        return True

    # Non-Live tasks process commands serially. A dropped socket must still
    # revoke a local prompt while the server is waiting for its result.
    closed = None if args.realtime else asyncio.create_task(ws.wait_closed())
    answer = ""
    try:
        while not stop.stopped:
            if pending and pending.done():
                await pending
                pending = None
            if mic and mic.done():
                await mic
                return RunResult("stopped")
            now = clock.time()
            if not seq or (not pending and now - last >= FRAME_INTERVAL):
                frame = brain.ring.newest()
                if not frame:
                    return RunResult("stopped")
                seq += 1
                prev = sent.get(seq - 1)
                same = unchanged(prev, frame)
                if ui.controls and (not same or ui.controls.latest is None):
                    table = await ui.controls.wait_for(frame.seq, frame.width, frame.height)
                    if table:
                        await send(ws, "ax.elements", table=table.table, frame_seq=seq,
                                   frame=[frame.width, frame.height], truncated=table.truncated,
                                   elements=[dict(e, n=n) for n, e in table.elements.items()])
                elif ui.controls:
                    await send(ws, "ax.elements", table=ui.controls.latest.table, frame_seq=seq,
                               frame=[frame.width, frame.height], unchanged=True)
                if stop.stopped:
                    break
                await ws.send(HEADER.pack(1, frame.t, seq) + frame.jpeg)
                # Retain only references to the current frame, bounded even during stillness.
                sent = {k: frame for k in sent if k > seq - MAX_COMMANDS} if same else {}
                sent[seq] = frame
                last = now
                if seq == 1:
                    if args.realtime:
                        await send(ws, "live.start", provider=args.live_model, speak=args.native_voice)
                    else:
                        await send(ws, "input.text.append", text=args.text)
            try:
                raw = await asyncio.wait_for(ws.recv(), 0.2)
            except TimeoutError:
                continue
            if isinstance(raw, bytes):
                if player and HEADER.unpack_from(raw)[0] == 3:
                    player.write(raw[HEADER.size:])
                continue
            event = json.loads(raw)
            kind, data = event["type"], event["data"]
            if kind == "live.state" and args.realtime:
                if not data["on"]:
                    if mic:
                        raise TransportLost("独立 Brain 已断开 Live")
                    raise ValueError("无法开启 Live，请检查服务端模型和语音隐私设置")
                if not mic:
                    if args.native_voice:
                        try:
                            player = Player()
                        except (OSError, RuntimeError):
                            ui.send(dict(type="playback", text="本机无法播放实时音频，已切回文字"))
                    ui.send(dict(type="listening", local=False, native_voice=bool(player)))
                    mic = asyncio.create_task(pump_audio(ws, ui, stop))
            elif kind == "live.activity" and mic:
                user = data.get("who") == "user"
                if data.get("interrupted") or user and data.get("active"):
                    if player:
                        player.flush()
                    fresh_speech = False
                    brain.interrupt("live speech")
                    if ui.pending:
                        ui.receive(dict(id=ui.pending[0], allow=False))
                elif user and not pending:
                    brain.interrupted.clear()
                    fresh_speech = True
                ui.send(dict(type="activity", active=bool(data.get("active")), interrupted=bool(data.get("interrupted"))))
            elif kind == "live.transcript" and mic and data.get("role") in ("user", "agent"):
                if data["role"] == "user" and data.get("final") and data.get("text") and not pending:
                    brain.interrupted.clear()
                    fresh_speech = True
                ui.send(dict(type="transcript", role=data["role"], final=data.get("final") is True,
                             text=str(data["text"])[:MAX_TEXT]))
            elif kind == "say":
                answer = str(data["text"])[:MAX_TEXT]
                ui.send(dict(type="action", text=answer, point=None, reply=True))
            elif kind == "error":
                return RunResult("error", error="独立 Brain 返回错误，请检查服务端模型配置")
            elif kind in ("confirm.request", "computer.commands"):
                if pending:
                    if not pending.done():
                        raise ValueError("独立 Brain 不允许并发授权")
                    await pending
                pending = asyncio.create_task(command(kind, data))
                if closed is not None:
                    await asyncio.wait((pending, closed), return_when=asyncio.FIRST_COMPLETED)
                    if not pending.done():
                        brain.interrupt("connection closed")
                        return RunResult("stopped", "独立 Brain 已断开，待确认操作已撤销")
                    if not await pending:
                        return RunResult("stopped", "已拒绝操作或目标画面已改变")
                    pending = None
            elif kind == "task.updated" and not args.realtime and data.get("origin") == "user":
                if data["state"] in ("done", "stopped"):
                    return RunResult(data["state"], answer)
        return RunResult("stopped")
    finally:
        tasks = [task for task in (closed, pending, mic) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if player:
            player.close()
