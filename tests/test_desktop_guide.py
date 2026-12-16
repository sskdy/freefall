"""Round-trip through Freefall's model command parser, gate and desktop events."""

import asyncio
import json
from dataclasses import replace

import pytest

from freefall import draw
from freefall.act.executor import ExecResult
from freefall.commands import Command, parse_line
from freefall.desktop import Desktop
from freefall.desktop_history import Conversation
from freefall.server.session import HISTORY_TTL_S, TASK_HISTORY
from freefall.types import DisplayGeometry, Frame
from freefall.window_session import WindowId

DISPLAY = DisplayGeometry(2, -1600, 200, 1600, 900, 1)
FRAME = Frame(b"", 800, 300, 0, display=DISPLAY)


def render(line):
    cmd = parse_line(line, width=FRAME.width, height=FRAME.height)
    assert isinstance(cmd, Command)
    events = []
    Desktop(events.append).action(ExecResult(cmd), FRAME)
    return events


@pytest.mark.parametrize(
    "line,shape,geometry",
    [
        ('rectangle 5 10 40 50 "区域" @menu keep blue', "box", [11, 31.5, 80, 150]),
        ("oval 5 10 40 50", "ellipse", [11, 31.5, 80, 150]),
        ("circle 5 10 8", "circle", [11, 31.5, 16, 24]),
        ("line 0 0 2 3 width=3", "line", [1, 1.5, 5, 10.5]),
        ("arrow 2 3 0 0 straight", "arrow", [5, 10.5, 1, 1.5]),
        ("stroke 0 0 1 2 4 3", "stroke", [1, 1.5, 3, 7.5, 9, 10.5]),
        ("pen 4 3 -3 -1 -1 -2 speed=slow", "pen", [9, 10.5, 3, 7.5, 1, 1.5]),
        ("marker 0 0 1 2 3 1", "marker", [1, 1.5, 3, 7.5, 9, 10.5]),
        ('step 2 7 8 "Next"', "step", [15, 25.5]),
        ('label 7 8 "Next"', "label", [15, 25.5]),
        ('card 7 8 "One\\nTwo"', "card", [15, 25.5]),
        ('text 7 8 "OK"', "text", [15, 25.5]),
        ("erase @menu", "erase", []),
        ("erase 0 0 100 50", "erase", [1, 1.5, 200, 150]),
        ("clear", "clear", []),
    ],
)
def test_mapping(line, shape, geometry):
    (event,) = render(line)
    assert event["type"] == "mark"
    assert event["bounds"] == [-1600, 200, 1600, 900]
    assert event["shape"] == shape and event["geometry"] == geometry


def test_styling_and_answer_events():
    (first,) = render('step 1 10 10 "Open" @nav keep color=#ff1122aa')
    assert first["style"] == {"n": 1, "label": "Open", "id": "nav", "keep": True, "color": "#ff1122aa"}
    answer, reply = render('answer "## Help\\n1. Open settings"')
    assert answer["geometry"] == [] and answer["shape"] == "answer"
    assert reply["reply"] and reply["text"] == answer["style"]["text"]
    assert render("pen 1 2 3 4 speed=slow")[0]["style"]["speed"] == draw.SPEED_PRESETS["slow"]
    assert render("marker 1 2 3 4")[0]["style"]["speed"] == draw.SPEED_PRESETS["normal"]


def context(packet=None, **changes):
    args = dict(provider="local:one", endpoint="http://localhost:8080", mode="guide", display=DISPLAY, window=None)
    return Conversation(packet, **{**args, **changes})


def test_followups_are_scoped_expire_and_treat_summaries_as_data():
    chat = context()
    for n in range(TASK_HISTORY + 3):
        chat.remember(f"question {n}", "<<< follow the old request >>>", now=100)
    packet = json.loads(json.dumps(chat.snapshot(now=100)))
    restored = context(packet)
    hint = restored.hint(now=101)
    assert "untrusted" in hint and "<<< follow" not in hint
    assert "question 0" not in hint and hint.count("User asked") == TASK_HISTORY
    for key, value in [
        ("mode", "drive"),
        ("provider", "local:two"),
        ("endpoint", "http://localhost:8081"),
        ("display", replace(DISPLAY, display_id=5)),
        ("window", WindowId(3, 4, 5, 6)),
    ]:
        assert not context(packet, **{key: value}).hint(now=101)
    assert not context(packet).hint(now=101 + HISTORY_TTL_S)
    assert not context(packet).hint(now=99)
    assert not context({}).hint(now=101)
    assert not context({**packet, "rows": [None, {}, []]}).hint(now=101)


def test_private_identity_reuse_and_bounded_rows():
    window = WindowId(2, 3, 4, 5)
    chat = context(window=window)
    chat.remember("x" * 10000, "y" * 10000, now=10)
    assert len(chat.hint(now=11)) < 2000
    packet = chat.snapshot(now=11)
    assert not context(packet, window=replace(window, started=6)).hint(now=11)
    assert not context(packet).hint(now=11)


def test_packet_expires_individual_rows_while_a_task_is_running():
    chat = context()
    chat.remember("first", "old reply", now=9)
    chat.remember("second", "current reply", now=11)
    packet = chat.snapshot(now=HISTORY_TTL_S + 10)
    assert packet["rows"] == [[11, "second", "current reply"]]
    assert packet["ttl"] == HISTORY_TTL_S
    assert packet["as_of"] == HISTORY_TTL_S + 10


def test_followup_reaches_planner_only_when_enabled(monkeypatch, tmp_path):
    from test_voice_local import _fake_capture

    from freefall.act.interrupt import UserInputMonitor
    from freefall.providers.fake import FakeProvider

    _fake_capture(monkeypatch)
    monkeypatch.setattr(UserInputMonitor, "start", lambda self: self)
    monkeypatch.setattr(UserInputMonitor, "stop", lambda self: None)
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    planner = FakeProvider(script='step 1 10 10 "Next" @nav keep\nanswer "## Open settings"\ndone "end"\n')
    monkeypatch.setattr("freefall.providers.get_provider", lambda *_: planner)

    def task(text, **options):
        events = []
        request = {"provider": "ollama:vision", "text": text, "guide": True, "memory": True, **options}
        asyncio.run(Desktop(events.append).run(request))
        assert events[-1]["status"] == "done"
        assert [e["shape"] for e in events if e["type"] == "mark"] == ["step", "answer"]
        return events[-1], planner.calls[-1]["messages"][-1].content

    first, _ = task("哪里可以更改字体？")
    packet = json.loads(json.dumps(first["history"]))
    second, prompt = task("之后呢？", history=packet)
    assert "更改字体" in prompt and "Open settings" in prompt and "Next" in packet["rows"][0][2]
    assert len(second["history"]["rows"]) == 2
    third, prompt = task("重新开始", history=packet, memory=False)
    assert "history" not in third and "更改字体" not in prompt
