"""User-controlled Windows history and scoped planner memory. No screen or audio storage."""

import hashlib
import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from .config import split_spec
from .redact import MARK, redact
from .server.session import memory_hint
from .window_session import WindowId, bind

# Match the Mac's memory budget. History is separate and never a model prompt.
MEMORY_LIMIT = 12
ENTRY_LIMIT = 200
CONTEXT_LIMIT = 1500
HISTORY_LIMIT = 100
LIBRARY_BATCH = 16  # Keep escaped Unicode histories well below the WPF JSON message limit.
STEP_LIMIT = 64
CLOCKS = ("observation", "transport", "inference", "dispatch", "app_response", "feedback")
MAX_SCOPES = 32
MEMORY = ("recent", "preference", "note")
KINDS = ("history", *MEMORY)


def protect(data):
    import win32crypt

    return win32crypt.CryptProtectData(data, "Freefall", None, None, None, 1)


def unprotect(data):
    import win32crypt

    return win32crypt.CryptUnprotectData(data, None, None, None, 1)[1]


def recipient(cfg):
    from .cli import _key_vendor

    vendor = _key_vendor(cfg.provider) or split_spec(cfg.provider)[0]
    identity = [cfg.provider.strip(), cfg.base_url_unchecked(vendor)]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def application(window):
    """Bind a note to the verified executable, never the caption or a reused PID."""
    if not window:
        return ""
    import win32api
    import win32con
    import win32process

    target = bind(window)
    process = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ, False, window.pid)
    try:
        path = win32process.GetModuleFileNameEx(process, 0)
        target.check()
        if not path:
            raise ValueError("无法确认应用身份")
        return os.path.normcase(path)
    finally:
        process.Close()


def clean(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 4096:
        return ""
    text = redact(value.strip())
    return "" if MARK in text else text


class Library:
    def __init__(self, directory):
        self.path = Path(directory) / "windows-library.sqlite3"

    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=1)
        try:
            self._initialize(db)
        except Exception:
            db.close()
            raise
        return db

    @staticmethod
    def _initialize(db):
        db.executescript("""
            CREATE TABLE IF NOT EXISTS entries(
                id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
                scope TEXT NOT NULL, data BLOB NOT NULL
            );
            CREATE INDEX IF NOT EXISTS by_scope ON entries(kind,scope,id);
            CREATE TABLE IF NOT EXISTS settings(name TEXT PRIMARY KEY, enabled INTEGER);
        """)

    def startup(self):
        try:
            return self.settings(), False
        except (OSError, sqlite3.Error):
            return dict(archive=False, long_memory=False), True

    def settings(self, values=None):
        defaults = dict(archive=False, long_memory=False)
        if values is None and not self.path.exists():
            return defaults
        with closing(self.connect()) as db, db:
            if values is not None:
                if set(values) != defaults.keys() or any(type(v) is not bool for v in values.values()):
                    raise ValueError("设置无效")
                db.executemany("INSERT OR REPLACE INTO settings VALUES (?,?)", values.items())
            for key, enabled in db.execute("SELECT name,enabled FROM settings"):
                if key in defaults:
                    defaults[key] = enabled == 1
        return defaults

    @staticmethod
    def scope(kind, model, app):
        if kind not in KINDS or (kind == "note" and not app) or (kind in MEMORY and not model):
            raise ValueError("请选择模型，应用备注还需要选定一个窗口")
        if kind == "history":
            return ""
        return hashlib.sha256(json.dumps([model, app if kind != "preference" else ""]).encode()).hexdigest()

    def write(self, kind, record, model="", app=""):
        scope = self.scope(kind, model, app)
        title = clean(record.get("title"))
        if not title:
            raise ValueError("请填写内容，包含敏感凭据的文本不会保存")
        row = dict(title=title, at=time.time())
        limit = HISTORY_LIMIT if kind == "history" else MEMORY_LIMIT
        if kind == "history":
            row.update({k: record[k] for k in ("mode", "status", "seconds", "steps", "replayable") if k in record})
        else:
            if kind != "recent" and len(title) > ENTRY_LIMIT:
                raise ValueError("每条偏好或备注最多 200 个字符")
            row.update(title=title[:ENTRY_LIMIT], app=Path(app).name, recipient=model)
        blob = protect(json.dumps(row, ensure_ascii=False).encode())
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if kind in MEMORY:
                for old in self._rows(db, kind, scope):
                    if old["title"].casefold() == row["title"].casefold():
                        db.execute("DELETE FROM entries WHERE id=?", (old["id"],))
                        break
            db.execute("INSERT INTO entries(kind,scope,data) VALUES (?,?,?)", (kind, scope, blob))
            db.execute("""DELETE FROM entries WHERE id IN
                (SELECT id FROM entries WHERE kind=? AND scope=? ORDER BY id DESC LIMIT -1 OFFSET ?)""",
                (kind, scope, limit))
            if kind in MEMORY:
                db.execute("""DELETE FROM entries WHERE id IN
                    (SELECT id FROM entries WHERE kind=? ORDER BY id DESC LIMIT -1 OFFSET ?)""",
                    (kind, limit * MAX_SCOPES))

    def _rows(self, db, kind, scope=None):
        query = "SELECT id,data FROM entries WHERE kind=?"
        params = [kind]
        if scope is not None:
            query += " AND scope=?"
            params.append(scope)
        for key, data in db.execute(query + " ORDER BY id DESC", params):
            yield dict(json.loads(unprotect(data)), id=key, kind=kind)

    def list(self, kind):
        if kind not in KINDS:
            raise ValueError("无效的记录类型")
        with closing(self.connect()) as db:
            return list(self._rows(db, kind))

    def delete(self, kind, key=None):
        kinds = MEMORY if kind == "memory" else (kind,)
        if any(k not in KINDS for k in kinds) or key is not None and type(key) is not int:
            raise ValueError("无效的记录类型")
        with closing(self.connect()) as db, db:
            for item in kinds:
                db.execute("DELETE FROM entries WHERE kind=? AND (? IS NULL OR id=?)", (item, key, key))

    def context(self, model, app):
        sections = {}
        with closing(self.connect()) as db:
            for kind in ("note", "preference", "recent"):
                if kind == "note" and not app:
                    continue
                scope = self.scope(kind, model, app)
                entries = [row["title"] for row in self._rows(db, kind, scope)]
                if entries:
                    sections[kind] = entries
        # Keep valid JSON with whole entries, newest first, and reserve space
        # for all three sources even when there are many application notes.
        output = {}
        for i in range(MEMORY_LIMIT):
            for kind, rows in sections.items():
                if i >= len(rows):
                    continue
                candidate = {**output, kind: [*output.get(kind, ()), rows[i]]}
                if len(json.dumps(candidate, ensure_ascii=False)) <= CONTEXT_LIMIT:
                    output = candidate
        return json.dumps(output, ensure_ascii=False) if output else ""

    def manage(self, data, cfg):
        op = data["library"]
        kind = data.get("kind")
        if op == "save" and kind in ("preference", "note"):
            window = WindowId.parse(data.get("window")) if kind == "note" else None
            self.write(kind, {"title": data["text"]}, recipient(cfg), application(window))
        elif op == "delete":
            key = data.get("id")
            if type(key) is not int or key <= 0:
                raise ValueError("请先选择一条记录")
            self.delete(kind, key)
        elif op == "clear" and kind in ("history", "memory"):
            self.delete(kind)
        elif op == "settings":
            if not isinstance(data.get("values"), dict):
                raise ValueError("设置无效")
            self.settings(data["values"])
        elif op != "list":
            raise ValueError("未知记录操作")
        memory = [row for k in MEMORY for row in self.list(k)]
        current = recipient(cfg)
        for row in memory:
            row["current"] = row.pop("recipient", "") == current
        return dict(type="library", settings=self.settings(), history=self.list("history"), memory=memory)

    def respond(self, data, cfg, send):
        result = self.manage(data, cfg)
        for kind in ("history", "memory"):
            rows = result.pop(kind)
            for start in range(0, len(rows), LIBRARY_BATCH):
                send(dict(type="library_rows", kind=kind, rows=rows[start:start + LIBRARY_BATCH]))
        send(result)


class Journal:
    """One local run. Record action kinds and elapsed times, never typed values or tool payloads."""

    def __init__(self, args, cfg, data):
        self.library = Library(cfg.data_dir)
        self.model = recipient(cfg)
        self.memory = data.get("long_memory") is True
        self.archive = data.get("archive") is True
        self.replay = data.get("replay") is True
        self.start = time.monotonic()
        self.mode = (
            "Live" if args.realtime else "后台" if args.background else
            "控制" if args.live else "指导" if args.guide else "预演"
        )
        self.title = "Live" if args.realtime else clean(args.text)
        self.remote = bool(getattr(args, "brain_url", ""))
        self.live = args.realtime
        self.steps = []
        self.status = "error"
        self.app = ""

    def hint(self, window):
        if not self.memory:
            return ""
        self.app = application(window)
        context = self.library.context(self.model, self.app)
        return memory_hint(context) if context else ""

    def action(self, result, timing):
        state = "failed" if result.error else "executed" if result.injected else "shown"
        self.step(result.command.verb, state, timing)

    def step(self, verb, status, timing=None):
        self.steps.append((verb, status, round(time.monotonic() - self.start, 2), timing))
        del self.steps[:-STEP_LIMIT]

    def finish(self):
        if not self.title:
            return
        if self.archive:
            # Feedback can arrive after dispatch. Only serialize the six numeric
            # clocks, never timing.command, timing.extra or action arguments.
            steps = []
            for verb, state, elapsed, timing in self.steps:
                clocks = timing.clocks() if timing else {}
                steps.append([verb, state, elapsed, [clocks.get(name) for name in CLOCKS]])
            self.library.write("history", dict(
                title=self.title, mode=self.mode, status=self.status, steps=steps,
                seconds=round(time.monotonic() - self.start, 2), replayable=not self.live,
            ))
        if self.memory and not self.remote and not self.live and not self.replay and self.status in {"done", "asked"}:
            self.library.write("recent", dict(title=self.title), self.model, self.app)
