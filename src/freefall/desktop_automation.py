"""Private-window UIA. Only the desktop client owns native element handles."""

import asyncio
import secrets
import time

from . import draw
from .elements import ElementStore, MAX_ELEMENTS, parse_table

PROVIDER_SETTLE_S = 0.5  # Some providers build their accessibility tree on first contact.
TABLE_TTL_S = 1.0  # The control tree can change without a new screenshot.


class Controls(ElementStore):
    def __init__(self, rpc, display, source=None):
        self.source = source
        self.revision = getattr(source, "revision", 0)
        super().__init__()
        self.rpc = rpc
        self.apply_native = None
        self.focus = None
        self.verified = None
        self.display = display
        self.lock = asyncio.Lock()

    def for_frame(self, width, height):
        if self.source and (self.display != self.source.target.display or self.revision != getattr(self.source, "revision", 0)):
            self.clear()
        return super().for_frame(width, height)

    async def wait_for(self, seq, width, height, timeout=None):
        async with self.lock:
            current = self.for_frame(width, height)
            if current is not None and current.frame_seq >= seq and time.monotonic() - current.t < TABLE_TTL_S:
                return current
            if self.source:
                self.display = self.source.target.display
                self.revision = getattr(self.source, "revision", 0)
            d = self.display
            first = not self.received
            started = time.monotonic()
            # One bounded second look for fast initial reads. Publish only
            # the final snapshot so concurrent callers never see interim ids.
            for attempt in range(2):
                token = secrets.token_hex(12)
                result = await self.rpc(
                    op="read", table=token, limit=MAX_ELEMENTS, bounds=[d.x, d.y, d.width_pt, d.height_pt]
                )
                if result.get("error") == "window_changed":
                    self.clear()
                    return None
                remaining = PROVIDER_SETTLE_S - (time.monotonic() - started)
                if not first or attempt or remaining <= 0:
                    break
                await asyncio.sleep(remaining)
            if self.source and (self.source.target.display != d or self.revision != getattr(self.source, "revision", 0)):
                return None
            sx, sy = width / self.display.width_pt, height / self.display.height_pt
            rows = []
            for item in result["elements"][:MAX_ELEMENTS]:
                row = dict(item)
                for key, scale in (("x", sx), ("w", sx), ("y", sy), ("h", sy)):
                    row[key] = round(item[key] * scale)
                rows.append(row)
            table = parse_table(dict(
                table=token, frame_seq=seq, frame=[width, height], elements=rows,
                truncated=result.get("truncated") is True or len(result["elements"]) > MAX_ELEMENTS,
            ))
            for row in rows:
                el = table.get(row["n"])
                if el is None:
                    continue
                for attr in ("selected", "readable", "enabled", "named", "focused"):
                    if type(row.get(attr)) is bool:
                        el[attr] = row[attr]
                if row.get("edit") in ("cells", "word", "slide"):
                    el["edit"] = row["edit"]
                if row.get("pattern") in ("select", "expand", "toggle", "invoke"):
                    el["pattern"] = row["pattern"]
                if type(row.get("container")) is int:
                    el["container"] = row["container"]
                if "actions" in row:
                    el["actions"] = [op for op in ("press", "type", "focus") if op in row["actions"]]
            self.put(table)
            return table

    def anchor(self, cmd):
        table, args = self.latest, cmd.args
        if table is None or self.for_frame(table.width, table.height) is not table:
            return None
        if "el" in args:
            if args["table"] == table.table and table.get(args["el"]) == args["element"]:
                return f"{table.table}:{args['el']}"
            return None
        # When the planner chose pixels, attach only an unambiguous smallest
        # enclosing control. Freehand strokes and erasures stay in screen space.
        if cmd.verb not in draw.ELEMENT_SHAPES or "x" not in args:
            return None
        x, y = args["x"] + args.get("w", 0) / 2, args["y"] + args.get("h", 0) / 2
        return self.hit_anchor(table, x, y)

    @staticmethod
    def hit_anchor(table, x, y, *, enabled=False):
        if not table:
            return None
        hits = sorted(
            (e["w"] * e["h"], n)
            for n, e in table.elements.items()
            if not e.get("edit") and (not enabled or e.get("enabled", True))
            and e["x"] <= x < e["x"] + e["w"] and e["y"] <= y < e["y"] + e["h"]
        )
        if not hits or (len(hits) > 1 and hits[0][0] == hits[1][0]):
            return None
        return f"{table.table}:{hits[0][1]}"

    async def execute(self, cmd):
        self.verified = None
        anchor = self.anchor(cmd)
        if not anchor:
            return "stale_target"
        actions = cmd.args["element"].get("actions")
        if actions is not None and cmd.verb.removeprefix("el_") not in actions:
            return "unsupported_pattern"
        result = await self.rpc(op=cmd.verb, anchor=anchor, text=cmd.args.get("text", ""))
        if result.get("error"):
            if result["error"] == "stale_target":
                self.clear()
            return result["error"]
        if "hwnd" in result:
            # UIA lookup crosses a process boundary. Focus may have changed
            # during the lookup, before any native input has been sent.
            if self.focus and not await self.focus.wait():
                return "stale_target"
            if not self.apply_native or not self.anchor(cmd):
                return "stale_target"
            try:
                self.apply_native(cmd, result["hwnd"], result["bounds"])
            except Exception:
                return "native_control_unavailable"
            if cmd.verb == "el_type":
                self.verified = cmd
            return None
        if result.get("ok") is not True:
            return "unconfirmed_action"
        if result.get("verified") is True:
            self.verified = cmd
        return None
