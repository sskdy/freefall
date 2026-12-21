"""Local desktop sessions. UTF-8 JSON lines over inherited pipes only."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import sys
from contextlib import contextmanager, nullcontext
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

from . import draw
from .act.events import HeldState, plan_events
from .act.executor import ExecResult
from .act.mapping import Mapping
from .cli import DEFAULT_PING_MODELS, _config_from_args, _run_async, build_parser
from .commands import POINTER, describe_command
from .config import DEFAULT_BASE_URLS, DEFAULT_KEY_ENVS, check_base_url, load_config, split_spec
from .desktop_center import brain_url, enforce, process_name, profile
from .desktop_keys import update_key, use_key
from .providers import VENDORS
from .redact import redact
from .window_session import MAX_WINDOWS, WindowId

# Bounded UTF-8 request including the optional recent turns and escaped text.
MAX_LINE = 128 * 1024
DEMO = "fake:demo"
# One visual review per observation. Bound queueing and inference by the
# average time available per turn, even on a slow gateway.
MAX_REVIEW_SECONDS = 12.0


def _shared_bailian_workspace(values):
    """Allow sharing only between official HTTPS endpoints in this project.

    Regional endpoints may share a key on the same official host. If the
    chat address names a workspace the Live address must name that one.
    """
    chat = urlsplit(values.get("FREEFALL_OPENAI_COMPATIBLE_BASE_URL") or "")
    stream = urlsplit(values.get("FREEFALL_DASHSCOPE_BASE_URL") or "")
    for url in (chat, stream):
        if url.scheme != "https" or url.port not in (None, 443) or url.query or url.fragment:
            return False
    if chat.path.rstrip("/") != "/compatible-mode/v1" or stream.path.rstrip("/") != "/api-ws/v1":
        return False
    from .live.qwen import REGIONAL_HOSTS

    if stream.hostname in REGIONAL_HOSTS.values():
        return chat.hostname == stream.hostname

    workspace, _, suffix = (stream.hostname or "").partition(".")
    region, _, domain = suffix.partition(".")
    prefix, _, identifier = workspace.partition("-")
    return (
        domain == "maas.aliyuncs.com"
        and region in REGIONAL_HOSTS
        and workspace.isascii()
        and prefix.isalpha()
        and identifier.isalnum()
        and chat.hostname in {stream.hostname, REGIONAL_HOSTS[region]}
    )


@contextmanager
def project_env(path: Path):
    """Read only provider settings from the launcher's explicit project root."""
    values = dotenv_values(path, encoding="utf-8-sig", interpolate=False) if path.is_file() else {}
    from .config import _private_gateway, validate_private_gateway

    grant = values.get("FREEFALL_NEW_API_HTTP_ENDPOINT") or ""
    if grant and values.get("FREEFALL_NEW_API") == "1" and grant == values.get("FREEFALL_OPENAI_COMPATIBLE_BASE_URL"):
        validate_private_gateway(grant)
    else:
        grant = ""
    token = _private_gateway.set(grant)
    try:
        with _project_settings(values, grant) as selected:
            yield selected
    finally:
        _private_gateway.reset(token)


@contextmanager
def _project_settings(values, grant):
    selected = (values.get("FREEFALL_PROVIDER") or "").strip() or DEMO
    vendor, model = split_spec(selected)
    if vendor not in VENDORS or (not model and vendor not in ("chatgpt", "codex")) or not selected.isprintable():
        raise ValueError(".env 中的 FREEFALL_PROVIDER 应为 vendor:model")
    allowed = {key for names in DEFAULT_KEY_ENVS.values() for key in names}
    allowed.update({"FREEFALL_PROVIDER", "FREEFALL_LIVE_PROVIDER", "FREEFALL_DECISION_PROVIDER"})
    mode = values.get("FREEFALL_NEW_API") or "0"
    if mode not in ("0", "1"):
        raise ValueError("FREEFALL_NEW_API 应为 0 或 1")
    if mode == "1":
        from .desktop_center import address

        gateway = grant or address(values.get("FREEFALL_OPENAI_COMPATIBLE_BASE_URL"), "https", "http")
        key = (values.get("OPENAI_COMPATIBLE_API_KEY") or "").strip()
        if not gateway.endswith("/v1") or not key:
            raise ValueError("New API 需要以 /v1 结尾的地址和 OPENAI_COMPATIBLE_API_KEY")
        # Bind both transports to one validated endpoint, even after migrating
        # from a project with a separate DashScope host and credential.
        values["FREEFALL_DASHSCOPE_BASE_URL"] = gateway
        values["DASHSCOPE_API_KEY"] = values["OPENAI_COMPATIBLE_API_KEY"] = key
    for name in DEFAULT_BASE_URLS.keys() | DEFAULT_KEY_ENVS.keys():
        key = f"FREEFALL_{name.upper().replace('-', '_')}_BASE_URL"
        if values.get(key):
            check_base_url(name, values[key])
            allowed.add(key)
    overrides = {k: v for k, v in values.items() if k in allowed and v}
    overrides["FREEFALL_NEW_API"] = mode
    if (
        overrides.get("OPENAI_COMPATIBLE_API_KEY")
        and not (overrides.get("DASHSCOPE_API_KEY") or os.getenv("DASHSCOPE_API_KEY"))
        and _shared_bailian_workspace(overrides)
    ):
        overrides["DASHSCOPE_API_KEY"] = overrides["OPENAI_COMPATIBLE_API_KEY"]
    previous = {k: os.getenv(k) for k in overrides}
    try:
        os.environ.update(overrides)
        yield selected
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def model_catalog(selected):
    from .desktop_library import Library

    cfg = load_config()
    settings, storage_error = Library(cfg.data_dir).startup()
    defaults = [DEMO, selected, cfg.provider, *DEFAULT_PING_MODELS.values()]
    return dict(
        type="models",
        settings=settings,
        storage_error=storage_error,
        max_windows=MAX_WINDOWS,
        options=list(dict.fromkeys(defaults)),
        selected=selected,
        decision_provider=os.getenv("FREEFALL_DECISION_PROVIDER", "").strip(),
        live_model=os.getenv("FREEFALL_LIVE_PROVIDER", "").strip(),
    )


def prepare(data):
    if not isinstance(data, dict):
        raise ValueError("Expected a task")
    text = data.get("text")
    live = data.get("live", False)
    guide = data.get("guide", False)
    realtime = data.get("realtime", False)
    model = data.get("live_model", "")
    background = data.get("background", False)
    if not isinstance(realtime, bool) or not isinstance(model, str) or (model and not realtime):
        raise ValueError("无效的 Live 设置")
    drive = data.get("live_drive", False)
    vision = data.get("vision", False)
    if type(drive) is not bool or type(vision) is not bool or (drive and not realtime):
        raise ValueError("无效的实时控制设置")
    if realtime:
        from .live import LIVE_VENDORS

        if live is not drive or sum(v is True for v in (guide, background, drive)) != 1 or (drive and not model):
            raise ValueError("Live 需要明确选择指导、窗口操作或全局控制")
        if background and (not model or data.get("uia") is not True):
            raise ValueError("Live 单窗口操作需要实时模型和控件服务")
        if model:
            vendor, name = split_spec(model)
            if not name or vendor not in LIVE_VENDORS or vendor == "fake" or not model.isprintable():
                raise ValueError("请选择实时语音模型")
        text = "Live"
    window = WindowId.parse(data["window"]) if data.get("window") is not None else None
    private = window is not None
    if data.get("private", private) is not private:
        raise ValueError("共享范围与窗口选择不一致")
    if not isinstance(background, bool) or (background and (window is None or live or guide)):
        raise ValueError("后台操作需要选择一个窗口")
    partners = data.get("partners", [])
    if not isinstance(partners, list) or len(partners) >= MAX_WINDOWS or (partners and not (realtime and background)):
        raise ValueError("协作窗口仅适用于 Live 后台操作，且不能超出共享上限")
    partners = [WindowId.parse(item) for item in partners]
    overview, native_voice = data.get("overview", False), data.get("native_voice", False)
    if type(overview) is not bool or (overview and not partners):
        raise ValueError("联合画面需要明确选择多个协作窗口")
    if type(native_voice) is not bool or (native_voice and not model):
        raise ValueError("原生语音播放需要实时模型")
    if partners and len({item.hwnd for item in [window, *partners]}) != len(partners) + 1:
        raise ValueError("不能重复选择同一个窗口")
    if window and live:
        raise ValueError("单窗口共享不能使用全局控制，请选择后台模式")
    if not isinstance(guide, bool) or (guide and live):
        raise ValueError("Guide never controls the computer")
    spec = DEMO if data.get("local_only") is True else data.get("provider", DEMO)
    if not isinstance(text, str) or not text.strip() or not isinstance(live, bool):
        raise ValueError("Expected task text and a boolean live flag")
    if not isinstance(spec, str) or split_spec(spec)[0] not in VENDORS:
        raise ValueError("Use vendor:model")
    local_only, smart, navigation = (data.get(name, False) for name in ("local_only", "smart", "navigation"))
    if any(type(v) is not bool for v in (local_only, smart, navigation)):
        raise ValueError("无效的桌面执行设置")
    if (local_only and (guide or realtime or smart)) or (navigation and (not background or realtime)):
        raise ValueError("该模式不支持所选授权范围")
    app_scope = data.get("application_scope", False)
    if type(app_scope) is not bool or app_scope and (
        not background or partners or navigation or data.get("uia") is not True
    ):
        raise ValueError("应用共享仅适用于启用控件服务的后台任务，不能同时授权免确认切换或其他应用")
    if smart and (realtime or not (background or live)):
        raise ValueError("模型核验仅用于非实时执行任务")
    from .desktop_actions import AUTHORIZATION, TaskReview
    from .audio.winmm import validate_device

    validate_device(data.get("microphone"))
    authorization = data.get("authorization")
    execution = data.get("execution_mode")
    if execution is not None:
        if execution not in ("cautious", "autonomous", *TaskReview.grants) or not (live or background) or (
            realtime or navigation or authorization is not None or local_only or data.get("brain_url")
            or data.get("replay") or app_scope or (background and data.get("uia") is not True)
        ):
            raise ValueError("执行模式仅适用于本机控制或指定窗口的后台任务")
        smart = execution in TaskReview.grants
    if authorization is not None and (
        not isinstance(authorization, str) or authorization not in AUTHORIZATION or navigation
        or not background or app_scope or data.get("uia") is not True
    ):
        raise ValueError("任务授权仅适用于本次明确指定的后台窗口")
    decision = data.get("decision_provider", "")
    if decision == "":
        decision = spec
    if smart:
        if not isinstance(decision, str) or not decision.isprintable():
            raise ValueError("核验模型需要 vendor:model")
        vendor, name = split_spec(decision)
        if vendor not in VENDORS or vendor == "fake" or not name:
            raise ValueError("请选择有效的核验模型")
    scripted = split_spec(spec)[0] == "fake"
    if vision and (scripted or not model):
        raise ValueError("视觉辅助需要实时模型和支持图片的规划模型")
    if scripted and not data.get("brain_url") and (live or guide or background or spec != DEMO) and not model and not local_only:
        raise ValueError("Demo is available only in preview")
    live = live or background
    args = build_parser().parse_args(["run", "--live" if live else "--dry-run"])
    args.provider, args.text, args.decider = spec.strip(), text.strip(), "local"
    args.guide = guide
    args.local_only, args.smart, args.navigation = local_only, smart, navigation
    args.authorization = authorization
    args.execution_mode = execution
    args.decision_provider = decision.strip() if smart else None
    args.application_scope = app_scope
    args.instant = None
    args.window = window
    args.partners = partners
    args.motion_tolerance = data.get("motion_tolerance", 0)
    # Cap the dead zone at half a typical 24 px control. Clicks and keys always interrupt.
    if type(args.motion_tolerance) is not int or not 0 <= args.motion_tolerance <= 12:
        raise ValueError("接管容差应为 0 到 12 像素")
    args.overview, args.native_voice = overview, native_voice
    args.background = background
    args.realtime = realtime
    args.live_model = model
    args.vision = vision
    args.memory = data.get("memory") is True and not scripted and not model and not data.get("brain_url")
    args.history = data.get("history") if args.memory else None
    args.quiet = True
    args.draw = data.get("draw", True) is True
    args.draw_visible = args.draw and data.get("draw_visible") is True and not window
    args.screen_index = data.get("screen_index", 0)
    if type(args.screen_index) is not int or args.screen_index < 0:
        raise ValueError("无效的显示器编号")
    args.canvas = data.get("canvas", False)
    if type(args.canvas) is not bool or args.canvas and (not window or live or local_only):
        raise ValueError("应用多窗口画面只支持选定窗口后的预演与指导")
    args.excluded = enforce(data, [window, *partners] if window else [], drive=live,
                            relaxed=execution == "autonomous" or smart or navigation or bool(AUTHORIZATION.get(authorization)))
    args.foreground = private and not args.canvas and data.get("policy", {}).get("foreground", False)
    args.brain_url = brain_url(data["brain_url"]) if data.get("brain_url") else ""
    if args.brain_url:
        if smart or navigation or AUTHORIZATION.get(authorization) or local_only or data.get("replay"):
            raise ValueError("独立 Brain 需要逐步确认，不支持本地指令或历史回放")
        if partners or vision or (realtime and not model):
            raise ValueError("独立 Brain 使用服务端实时模型，暂不支持多窗口委派、本地听写或辅助核验")
        if background and not data.get("uia"):
            raise ValueError("独立 Brain 后台模式需要本机控件核验")
    cfg = _config_from_args(args)
    if not local_only:
        profile(cfg, data)
    cfg.dry_run = not live
    if execution == "autonomous" and not background and not cfg.max_turns:
        # A single-input turn needs a separate observation to verify progress.
        actions = cfg.turns_for("drive")
        cfg.max_turns = actions + actions
    cfg.confirmations = execution != "autonomous"
    cfg.risk_check = "mutating" if cfg.confirmations else "off"
    if live:
        if execution in TaskReview.grants:
            budget = min(MAX_REVIEW_SECONDS, cfg.max_seconds / cfg.turns_for("drive"))
            cfg.risk_timeout_s = max(cfg.risk_timeout_s, budget)
        if execution not in TaskReview.grants and not navigation and authorization in (None, "cautious"):
            cfg.risk_threshold = 0.0
        cfg.risk_fast_path = False
    cfg.runs_dir = str(Path(cfg.data_dir) / "runs")
    return args, cfg


class Desktop:
    def __init__(self, send, local=None):
        from .desktop_actions import LocalRequests

        self.local = local or LocalRequests()
        self.system_actions = None
        self.decision_config = None
        self.application_capture = None
        self.focus = None
        self.send = send
        self.pending = None
        self.choice_count = 0
        self.task = None
        self.switch = None
        self.conversation = None
        self.annotations = ""
        self.journal = None
        self.long_hint = self.recovery = self.transfer = ""
        self.controls = self.query = None
        self.active_window = 1
        self.cancel_job = self.resume_job = self.review_job = None
        self.native_voice = self.overview = False
        self.authorization = None
        self.session = None
        self.targets = []
        self.speech = asyncio.Queue(maxsize=1)

    async def automation(self, **request):
        capture = self.application_capture
        if capture:
            target = capture.target
            if self.controls.display != target.display or self.controls.revision != capture.revision:
                return {"error": "window_changed" if request["op"] == "read" else "stale_target"}
            try:
                capture.validate_scope(target)
            except RuntimeError:
                return {"error": "window_changed" if request["op"] == "read" else "stale_target"}
            self.show_application_target(target)
        token = secrets.token_hex(16)
        answer = asyncio.get_running_loop().create_future()
        if self.query:
            raise RuntimeError("控件查询繁忙")
        self.query = token, answer
        try:
            self.send(dict(type="uia", id=token, foreground=self.focus is not None, **request))
            async with asyncio.timeout(6):
                response = await answer
            if response.get("failed"):
                raise RuntimeError("控件服务不可用，任务已停止")
            return response
        except TimeoutError:
            raise RuntimeError("控件服务超时，任务已停止") from None
        finally:
            self.query = None

    def session_hint(self, limit=None):
        parts = [part for part in (self.recovery, self.transfer, self.long_hint) if part]
        if limit and parts:
            # Reserve room for each authorized source on the bounded wire channel.
            budget = (limit - len(parts) + 1) // len(parts)
            parts = [part if len(part) <= budget else "…" + part[-(budget-1):] for part in parts]
        return "\n".join(parts)

    def restore(self, args, cfg, display, provider, brain):
        if hint := self.session_hint():
            brain.hints.append(hint)
            brain.private_hints.append(hint)
        if not args.memory:
            return
        from .desktop_history import Conversation

        mode = "guide" if args.guide else "background" if args.background else "drive" if args.live else "dry-run"
        if args.realtime:
            mode = "listening"
        endpoint = getattr(provider, "base_url", None) or cfg.base_url_unchecked(split_spec(cfg.provider)[0])
        self.conversation = Conversation(
            args.history, provider=cfg.provider, endpoint=str(endpoint), mode=mode, display=display, window=args.window
        )
        hint = self.conversation.hint()
        if hint:
            brain.hints.append(hint)
            brain.private_hints.append(hint)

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
        elif message.get("review_job") is True:
            if self.review_job and not self.pending:
                self.review_job()
        elif message.get("resume_job") is True:
            if self.resume_job and not self.pending:
                self.resume_job()
        elif message.get("stop_job") is True:
            if self.cancel_job:
                self.cancel_job()
        elif self.query and message.get("id") == self.query[0] and isinstance(message.get("uia"), dict):
            if not self.query[1].done():
                self.query[1].set_result(message["uia"])
        elif message.get("finish") is True or isinstance(message.get("utterance"), str):
            text = None if message.get("finish") else message["utterance"].strip()[:4096]
            if text != "":
                if self.speech.full():
                    self.speech.get_nowait()
                self.speech.put_nowait(text)
        elif self.pending:
            token, answer = self.pending
            if message.get("id") == token and not answer.done():
                allowed = message.get("allow") is True
                if self.choice_count:
                    choice = message.get("choice")
                    valid = type(choice) is int and 0 <= choice < self.choice_count
                    answer.set_result(choice if allowed and valid else None)
                else:
                    answer.set_result(allowed)

    async def ask(self, prompt, timeout=60, *, action=False, window=None, choices=()):
        if action and self.focus and not await self.focus.wait():
            return False
        if self.pending is not None:
            return False
        token = secrets.token_hex(16)
        answer = asyncio.get_running_loop().create_future()
        self.pending = token, answer
        self.choice_count = len(choices)
        try:
            event = {"type": "confirm", "text": prompt, "id": token, "action": action}
            if choices:
                event["choices"] = choices
            if window is not None:
                event["window"] = window
            self.send(event)
            async with asyncio.timeout(timeout):
                return await answer
        except TimeoutError:
            return False
        finally:
            self.pending = None
            self.choice_count = 0
            self.send({"type": "dismiss", "id": token})

    async def confirm(self, cmd, verdict):
        try:
            effect = ""
            if self.system_actions and cmd.verb in ("open", "copy"):
                effect = await asyncio.to_thread(self.system_actions.describe, cmd)
        except ValueError as exc:
            self.status(str(exc))
            return False
        if cmd.verb == "el_type":
            scope = cmd.args.get("element", {}).get("edit")
            effect = {
                "word": "将替换 Word 正文选区，空选区会在光标处插入。",
                "cells": "将以纯文本覆盖 Excel 所选矩形区域，制表符分列，换行分行。",
                "slide": "将替换 PowerPoint 所选文本框的全部文字。",
            }.get(scope, "将替换输入框中的全部内容。") + "\n"
        if el := cmd.args.get("element"):
            effect += f"窗口画面中的位置 ({el['x']}, {el['y']})，大小 {el['w']} × {el['h']}\n"
        return await self.ask(f"{effect}{describe_command(cmd)}\n{verdict.reason}", action=True)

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
        if cmd.verb == "done" and not result.error:
            return  # The result event carries the summary. Keep the last reply visible.
        if frame and not result.error and (cmd.verb in {"point_at", "el_point"} or cmd.verb in draw.ALL_DRAW_VERBS):
            self.mark(cmd, Mapping.for_frame(frame))
            if draw.base_verb(cmd.verb) != "answer":
                return
        point = None if result.error else self._point(result.events)
        reply = not result.error and cmd.verb in {"say", "answer", "el_answer"}
        text = cmd.args["text"] if reply else cmd.verb
        self.send({"type": "action", "text": result.error or text, "point": point, "reply": reply})

    def mark(self, cmd, mapping):
        a = cmd.args
        shape = draw.base_verb(cmd.verb)
        anchor = self.controls.anchor(cmd) if self.controls else None
        if self.conversation and shape != "answer":
            # Only successful visible annotations belong in a follow-up.
            # brain.confirmed also contains denied commands and typed text.
            label = draw.text_of(cmd)
            if label:
                self.annotations = (self.annotations + " " + label)[: self.conversation.ANSWER_LIMIT]
        if "element" in a:
            if not anchor:
                return
            box = a["element"]
            x, y, w, h = (box[k] for k in ("x", "y", "w", "h"))
            cx, cy = x + w // 2, y + h // 2
            if shape in {"box", "highlight", "ellipse"}:
                a = dict(a, x=x, y=y, w=w, h=h)
            elif shape == "arrow":
                a = dict(a, x1=cx - w, y1=cy - h, x2=cx, y2=cy)
            elif shape == "circle":
                a = dict(a, x=cx, y=cy, r=max(w, h) / 2)
            else:
                a = dict(a, x=cx, y=cy)
        if cmd.verb in {"point_at", "el_point"}:
            point = mapping.to_global(a["x"], a["y"])
            if anchor:
                self.send(dict(type="mark", shape="ellipse", anchor=anchor, style={},
                               geometry=[*mapping.scale_delta(x, y), *mapping.scale_delta(w, h)],
                               bounds=[mapping.origin_x, mapping.origin_y, mapping.width_pt, mapping.height_pt]))
            self.send({"type": "action", "text": a.get("label") or "↖", "point": list(point), "anchor": anchor})
            return

        def local(x, y):
            gx, gy = mapping.to_global(x, y)
            return gx - mapping.origin_x, gy - mapping.origin_y

        geometry = []
        if "moves" in a:
            x, y = a["x"], a["y"]
            geometry.extend(local(x, y))
            for dx, dy in a["moves"]:
                x, y = x + dx, y + dy
                geometry.extend(local(x, y))
        elif "pts" in a:
            for x, y in a["pts"]:
                geometry.extend(local(x, y))
        elif "x1" in a:
            geometry = [*local(a["x1"], a["y1"]), *local(a["x2"], a["y2"])]
        elif "x" in a:
            geometry.extend(local(a["x"], a["y"]))
            if "w" in a:
                geometry.extend(mapping.scale_delta(a["w"], a["h"]))
            elif "r" in a:
                geometry.extend(mapping.scale_delta(a["r"], a["r"]))
        style = {k: a[k] for k in ("id", "keep", "color", "width", "speed", "straight", "label", "text", "n") if k in a}
        if "moves" in a:
            style.setdefault("speed", draw.SPEED_PRESETS["normal"])
        bounds = [mapping.origin_x, mapping.origin_y, mapping.width_pt, mapping.height_pt]
        event = dict(type="mark", shape=shape, geometry=geometry, bounds=bounds, style=style)
        if anchor:
            event["anchor"] = anchor
        self.send(event)

    def status(self, text):
        self.send({"type": "status", "text": text[:2048]})

    def finish(self, result, brain, *, kind="result"):
        event = {"type": kind, "status": result.status, "text": result.error or result.summary or ""}
        if self.conversation and result.status in {"done", "asked"} and not result.error:
            answer = (" ".join(brain.said[-2:]) + self.annotations).strip() or result.summary or result.status
            self.conversation.remember(brain.task, answer)
            event["history"] = self.conversation.snapshot()
        self.send(event)

    async def run(self, data):
        if isinstance(data, dict) and "write_answer" in data:
            from .desktop_write import write_answer

            return await write_answer(self, data)
        args, cfg = prepare(data)
        self.excluded = args.excluded
        from .desktop_health import context

        self.recovery = context(data.get("dialogue", [])) if args.realtime else ""
        self.transfer = context(data.get("transfer", []))
        self.microphone = data.get("microphone")
        self.overview = args.overview
        self.native_voice = args.native_voice
        self.authorization = args.authorization
        if data.get("replay") and (args.live or args.realtime or args.guide):
            raise ValueError("历史任务仅支持预演")
        if (data.get("long_memory") is True or data.get("archive") is True) and (
            args.brain_url or args.local_only or args.live_model or split_spec(cfg.provider)[0] != "fake"
        ):
            from .desktop_library import Journal

            self.journal = Journal(args, cfg, data)
            output = self.send

            def track(event):
                if event["type"] in {"result", "cancelled"}:
                    self.journal.status = event.get("status", "cancelled")
                if event["type"] in {"scope", "job"}:
                    self.journal.step(event["type"], event.get("state", str(event.get("window", ""))))
                output(event)

            self.send = track
            try:
                return await self._run(args, cfg, data)
            except asyncio.CancelledError:
                self.journal.status = "stopped"
                raise
            finally:
                self.send = output
                try:
                    await asyncio.to_thread(self.journal.finish)
                except Exception:
                    self.send(dict(type="storage_error", text="本次记录保存失败，请检查本地存储"))
        return await self._run(args, cfg, data)

    async def _run(self, args, cfg, data):
        from .desktop_actions import SystemActions

        self.system_actions = SystemActions(private=args.window is not None, direct=args.execution_mode == "autonomous")
        self.vision = args.vision
        if args.canvas:
            scope = f"同一进程最多 {MAX_WINDOWS} 个可见窗口（含其他文档、新弹窗，按实际位置合成）"
        elif args.application_scope:
            scope = "所选应用的活动窗口"
        elif args.window:
            scope = "所选窗口"
        elif args.excluded:
            scope = "窗口遮蔽后的显示器（无法保护缩略图、通知、内嵌内容或瞬时变化）"
        else:
            scope = f"显示器 {args.screen_index}" if args.screen_index else "鼠标所在的显示器"
        if args.brain_url:
            payload = "任务文字和" + scope + "画面"
            if args.window and not args.canvas and data.get("uia"):
                payload += "、控件名称与内容"
            if args.realtime:
                payload += "、麦克风原声"
            if not await self.ask(f"向 {args.brain_url} 及其配置的模型发送{payload}？本机密钥不会转发。"):
                self.send({"type": "cancelled"})
                return 1
        elif (args.canvas or args.excluded and not args.window) and not await self.ask(
            f"允许向 {args.live_model or cfg.provider} 共享{scope}？"
        ):
            self.send({"type": "cancelled"})
            return 1
        if not args.canvas and not args.brain_url and not args.realtime and not args.guide and (args.local_only or args.provider != DEMO):
            args.instant = self.local.route(args)
            if args.instant and args.smart:
                args.execution_mode = "cautious"
                args.smart = False
            if not args.instant and args.local_only:
                raise ValueError("未识别的本地指令，未发送给模型")
        if args.instant and self.journal:
            # Local commands can contain literal input. Do not feed them into
            # future planner prompts via automatic recent-task memory.
            self.journal.memory = False
        if args.smart and not args.instant:
            cfg.decider = "structured:" + args.decision_provider
            if args.decision_provider != cfg.provider:
                # A manual/vault key is bound to the exact planner, even when the
                # verifier uses the same vendor. Resolve it from project settings.
                self.decision_config = load_config(overrides={"provider": args.decision_provider})
        if not args.live_model and not args.instant:
            if not args.brain_url:
                use_key(cfg, data.get("key"), saved=data.get("saved") is True)
            if args.smart:
                from .cli import _vendor_has_key

                if not _vendor_has_key(self.decision_config or cfg, cfg.decider):
                    raise ValueError("请先配置核验模型的 API Key，未开始控制")
        if self.journal and not args.instant:
            self.long_hint = await asyncio.to_thread(self.journal.hint, args.window)
        if not args.instant and (self.transfer or (self.long_hint and (args.live_model or args.brain_url))):
            destination = args.brain_url or args.live_model or cfg.provider
            if not await self.ask(f"允许向 {destination} 及其模型附带以下历史背景？不会继承操作授权。\n"
                                  + self.transfer + "\n" + self.long_hint):
                self.send({"type": "cancelled"})
                return 1
        app_disclosure = "共享所选进程的活动窗口及弹窗，包括同一进程内的其他文档。每次仅捕获一个窗口。"
        if args.realtime:
            from .audio.stt import voice_stays_local

            if args.live_model and voice_stays_local(cfg):
                raise ValueError("当前语音隐私设置禁止向云端发送麦克风音频")
            if args.application_scope:
                scope = app_disclosure
            sharing = "持续发送麦克风原声和变化的画面" if args.live_model else "持续本地听写，每次识别完成发送文字与当前画面"
            mode = "单窗口操作" if args.background else "全局控制" if args.live else "指导"
            if args.partners:
                mode = "跨窗口协作"
                scope = f"共 {len(args.partners) + 1} 个窗口，每次仅共享当前窗口，切换需确认，模型会保留之前的上下文"
            if args.overview:
                scope = f"持续共享全部 {len(args.partners) + 1} 个所选窗口。主画面可操作，其他窗口为只读缩略图。"
            if args.native_voice:
                sharing += "，播放实时模型返回的原声"
            if args.background:
                sharing += "，可查询窗口控件名称和位置"
            if args.vision:
                sharing += f"。开启视觉辅助后，定位、核验和委派时也会向 {cfg.provider} 发送当前画面"
                if args.authorization in ("smart", "task"):
                    sharing += "。低风险控件导航也将向该模型发送当前画面和操作上下文进行复核，可能额外计费"
            prompt = (
                f"Live {mode} · {args.live_model or cfg.provider}\n{scope} · {sharing}。"
                f"\n最长 {cfg.max_seconds:g} 秒，连按两次 Esc 结束。"
            )
            if self.recovery:
                prompt += "\n本次重新连接将附带最近最多 6 条对话作为背景，不恢复旧授权或执行旧任务。"
            if not await self.ask(prompt):
                self.send({"type": "cancelled"})
                return 1
        prompt = "允许在选定窗口中后台操作？" if args.background else "允许本次任务控制鼠标和键盘？"
        if args.realtime:
            if args.background:
                prompt += "仅限控件操作和窗口内滚动。"
            if args.authorization not in ("smart", "task"):
                prompt += "每一步都需确认。"
            prompt += "说话可撤销待确认的操作。"
            if args.overview and args.authorization == "task":
                prompt += "允许在已确认的委派计划中自动切换初始窗口。"
        if args.application_scope:
            prompt += app_disclosure
        if args.navigation or args.authorization in ("smart", "task"):
            extra = "、选择列表行及展开或收起树节点" if args.authorization == "task" else ""
            prompt += f"本次仅在已选窗口允许滚动、低风险标签切换{extra}。写入、提交仍需逐项确认。"
        elif args.authorization:
            prompt += "每次输入和滚动均需单独确认。"
        if args.execution_mode == "smart":
            prompt += "智能模式将连续执行已核验的低风险浏览、搜索和导航。"
        if args.execution_mode and args.smart:
            prompt += "删除、发送、付款或无法核验的操作仍需确认。连按两次 Esc 停止。"
        if args.smart and not args.instant:
            prompt += f"核验模型 {args.decision_provider} 将接收画面与任务上下文，可能额外计费。"
        source = "本地即时指令" if args.instant else args.brain_url or args.live_model or cfg.provider
        # In autonomous mode the user's Start action grants this one task.
        direct = args.execution_mode == "autonomous"
        if args.live and not direct and not await self.ask(f"{source} · {prompt}\n{args.text}"):
            self.send({"type": "cancelled"})
            return 1
        from .server.session import Session

        # Embed the same session owner used by the socket client. Input and
        # confirmation stay on the private desktop channel, never a TCP port.
        self.session = Session(cfg)
        self.session.platform = "windows"
        if args.background:
            self.session.mode = "background"
        elif args.live:
            self.session.mode = "drive"
        elif args.guide:
            self.session.mode = "guide"
        try:
            if args.window is None:
                return await _run_async(args, cfg, desktop=self)
            return await self.run_window(args, cfg, data)
        finally:
            await self.session.close()

    def show_application_target(self, target):
        from dataclasses import asdict
        import win32gui

        if self.query or not self.application_capture or target != self.application_capture.target:
            return
        if self.shown_target == target.identity:
            return
        self.shown_target = target.identity
        title = win32gui.GetWindowText(target.identity.hwnd)[:160]
        self.send(dict(type="app_window", identity=asdict(target.identity),
                       title=f"{title} · {target.identity.hwnd}"))

    async def discover(self):
        from .window_session import bind, choices, related, same_application, owned_popup

        if self.application_capture or not self.targets or len(self.targets) >= MAX_WINDOWS:
            return False
        current = self.targets[self.active_window - 1]
        selected = [t.identity for t in self.targets]
        async with asyncio.timeout(5):
            options = await asyncio.to_thread(choices)
        # Only the local picker sees captions. Discovery grants no access to pixels.
        candidates = list(related(current.identity, selected, options, include_owned=True))
        if getattr(self, "excluded", None):
            candidates = [c for c in candidates if process_name(WindowId.parse(c["window"])) not in self.excluded]
        if not candidates:
            return False
        labels = [f"{' '.join(item['title'].split())} · {item['window']['hwnd']}" for item in candidates]
        for index, candidate in enumerate(candidates):
            if not same_application(current.identity, WindowId.parse(candidate["window"])):
                labels[index] = "其他进程的关联弹窗 · " + labels[index]
        choice = await self.ask("选择要加入的窗口或关联弹窗。共享前仍需确认切换。", choices=labels)
        if type(choice) is not int:
            return False
        candidate = candidates[choice]
        window = WindowId.parse(candidate["window"])
        title = labels[choice]
        if not same_application(current.identity, window) and not owned_popup(current.identity, window):
            return False
        self.targets.append(bind(window))
        self.send(dict(type="added", title=title, identity=candidate["window"]))
        return True

    async def run_window(self, args, cfg, data):
        from .capture.window_win import WindowCapture
        from .window_session import bind

        self.targets = args.targets = [bind(item) for item in [args.window, *args.partners]]
        if args.canvas:
            from .desktop_scope import ApplicationCapture

            args.capture = ApplicationCapture(args.targets[0])
        elif args.application_scope:
            self.shown_target = args.window
            args.capture = self.application_capture = WindowCapture(args.targets[0], application=True)
        else:
            args.capture = WindowCapture(args.targets[0])
        try:
            if not args.canvas and data.get("uia") is True:
                from .desktop_automation import Controls

                self.controls = Controls(self.automation, args.capture.target.display, args.capture)
            return await _run_async(args, cfg, desktop=self)
        finally:
            args.capture.close()
            self.application_capture = None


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
    if isinstance(first, dict) and "diagnose" in first:
        from .desktop_health import report, capture

        from .audio.winmm import probe_input

        probes = {"capture": {"屏幕捕获": capture}, "input": {"麦克风权限": probe_input}}.get(first["diagnose"])
        ui.send(dict(type="health", checks=await asyncio.to_thread(report, probes)))
        return 0
    if isinstance(first, dict) and first.get("preview_scope") is True:
        from .desktop_scope import preview

        ui.send(dict(type="preview", jpeg=await asyncio.to_thread(preview, first)))
        return 0
    if isinstance(first, dict) and "accounts" in first:
        from . import accounts

        found = await asyncio.to_thread(accounts.detect)
        states = {
            accounts.SIGNED_IN: "已登录", accounts.SIGNED_OUT: "未登录", accounts.API_KEY_ONLY: "仅 API Key",
            accounts.UNKNOWN: "未知", accounts.TIMED_OUT: "检测超时", accounts.MISSING: "未找到",
        }
        ui.send(dict(type="accounts", text=" · ".join(f"{k} {states[v]}" for k, v in found.items())))
        return 0
    if isinstance(first, dict) and "probe_brain" in first:
        from .desktop_remote import probe
        provider = await probe(brain_url(first["probe_brain"]))
        ui.send(dict(type="brain", text="连接成功 · " + provider))
        return 0
    if isinstance(first, dict) and "ping" in first:
        from .cli import _ping

        spec = first["ping"]
        cfg = load_config(overrides={"provider": spec})
        profile(cfg, first)
        if first.get("key") or first.get("saved"):
            use_key(cfg, first.get("key"), saved=first.get("saved") is True)
        try:
            async with asyncio.timeout(20):
                ok, detail = await _ping(spec, cfg)
        except TimeoutError:
            ok, detail = False, "连接超时"
        ui.send(dict(type="ping", ok=ok, text=redact(detail)))
        return 0
    if isinstance(first, dict) and "voice" in first:
        from .desktop_voice import voice_session

        return await voice_session(ui, first, source)
    if isinstance(first, dict) and "library" in first:
        from .desktop_library import Library

        cfg = load_config(overrides={"provider": first["provider"]})
        profile(cfg, first)
        Library(cfg.data_dir).respond(first, cfg, ui.send)
        return 0
    if isinstance(first, dict) and "credential" in first:
        cfg = load_config(overrides={"provider": first["provider"]})
        profile(cfg, first)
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


async def serve(send, source, env_path):
    """One private WPF pipe, one active session. Never replay a request on failure."""
    from .desktop_actions import LocalRequests

    local = LocalRequests()
    current = None
    sequence = 0

    async def run(ui, request, seq):
        nonlocal current
        code = 1
        key = "FREEFALL_DESKTOP_KEY"
        previous = os.getenv(key)
        try:
            with project_env(env_path):
                code = await ui.run(request)
        except asyncio.CancelledError:
            send(dict(type="cancelled"))
        except Exception as exc:
            from .desktop_health import retry_reason

            event = dict(type="error", text=redact(str(exc))[:1024])
            if isinstance(request, dict) and request.get("realtime") is True and (reason := retry_reason(exc)):
                event["recover"] = reason
            send(event)
        finally:
            if previous is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = previous
            current = None
            send(dict(type="end", seq=seq, code=code))

    try:
        async for message in source:
            if not isinstance(message, dict) or type(message.get("seq")) is not int:
                raise ValueError("Invalid desktop request")
            if "request" in message:
                if message["seq"] != sequence + 1 or current is not None:
                    raise ValueError("Overlapping or stale desktop request")
                sequence = message["seq"]
                current = Desktop(send, local)
                current.task = asyncio.create_task(run(current, message.pop("request"), sequence))
                # A stop may already be buffered immediately behind the request.
                await asyncio.sleep(0)
            elif current and message["seq"] == sequence and not current.task.done():
                current.receive(message.pop("control", None))
    finally:
        if current:
            current.stop()
            await asyncio.gather(current.task, return_exceptions=True)
    return 0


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
        options = sys.argv[1:]
        # Worker.cs pins cwd to the app root. Standalone invocations must
        # never implicitly trust a .env in an arbitrary working directory.
        config = nullcontext(DEMO)
        if options[:1] == ["--project-env"]:
            if options[1:] == ["--serve"]:
                return asyncio.run(serve(send, messages(sys.stdin.fileno()), Path.cwd() / ".env"))
            config = project_env(Path.cwd() / ".env")
            options = options[1:]
        with config as selected:
            if options == ["--models"]:
                send(model_catalog(selected))
                return 0
            return asyncio.run(session(Desktop(send), sys.stdin.fileno()))
    except Exception as exc:
        from .desktop_health import retry_reason

        send({"type": "error", "text": redact(str(exc))[:1024], "recover": retry_reason(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
