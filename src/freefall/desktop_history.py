"""Bounded handoff between one-task workers. The GUI holds the packet in RAM."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict

from .redact import redact
from .server.session import HISTORY_TTL_S, TASK_HISTORY, history_hint


class Conversation:
    # Match the app session's question and Guide response limits.
    QUESTION_LIMIT = 300
    ANSWER_LIMIT = 600

    def __init__(self, packet, *, provider, endpoint, mode, display, window):
        scope = [provider, endpoint, mode, asdict(display), asdict(window) if window else None]
        self.scope = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
        self.rows = []
        if not isinstance(packet, dict) or packet.get("scope") != self.scope:
            return
        rows = packet.get("rows")
        if not isinstance(rows, list):
            return
        for row in rows[-TASK_HISTORY:]:
            if not isinstance(row, list) or len(row) != 3:
                continue
            at, question, answer = row
            if type(at) in (float, int) and isinstance(question, str) and isinstance(answer, str):
                self.rows.append([at, question[: self.QUESTION_LIMIT], answer[: self.ANSWER_LIMIT]])

    def snapshot(self, *, now=None):
        now = time.monotonic() if now is None else now
        rows = [row for row in self.rows if now - HISTORY_TTL_S < row[0] <= now]
        return {"scope": self.scope, "rows": rows, "as_of": now, "ttl": HISTORY_TTL_S}

    def hint(self, *, now=None):
        self.rows = self.snapshot(now=now)["rows"]
        return history_hint([(q, a, True) for _, q, a in self.rows]) if self.rows else ""

    def remember(self, question, answer, *, now=None):
        at = time.monotonic() if now is None else now
        self.rows.append([at, redact(question)[: self.QUESTION_LIMIT], redact(answer)[: self.ANSWER_LIMIT]])
        del self.rows[:-TASK_HISTORY]
