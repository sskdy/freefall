import asyncio

import pytest

from freefall.act.executor import Executor
from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.desktop import Desktop
from freefall.desktop_automation import Controls
from freefall.types import DisplayGeometry, Frame

DISPLAY = DisplayGeometry(7, -800, 200, 800, 600, 1)
FRAME = Frame(b"", 400, 300, 0, display=DISPLAY)
BUTTON = dict(n=1, role="AXButton", title="Next", x=100, y=20, w=80, h=40)


def test_table_scale_tracking_and_stale_commands():
    async def run():
        events = []

        async def rpc(**request):
            events.append(request)
            return {"elements": [BUTTON, {**BUTTON, "n": 2, "x": 900}]} if request["op"] == "read" else {"ok": True}

        controls = Controls(rpc, DISPLAY)
        table = await controls.wait_for(1, 400, 300)
        assert table.get(1)["w"] == 40 and len(table) == 1
        assert table is await controls.wait_for(1, 400, 300)
        ui = Desktop(events.append)
        ui.controls = controls
        executor = Executor(None, SessionClock(), elements=controls)
        for line in ['step 1 #1 "go" keep', 'box #1', 'point #1', 'circle 70 20 10']:
            cmd = parse_line(line, elements=table, width=400, height=300)
            ui.action(await executor.execute(cmd, FRAME), FRAME)
            assert events[-1]["anchor"] == table.table + ":1"
        assert events[-1]["geometry"][2:] == [20, 20]
        cmd = parse_line("press #1", elements=table)
        assert not (await executor.execute(cmd, FRAME)).injected
        assert not any(e.get("op") == "el_press" for e in events)
        executor.live = True
        assert (await executor.execute(cmd, FRAME)).injected
        assert events[-1]["op"] == "el_press"
        await controls.wait_for(2, 400, 300)
        stale = await executor.execute(cmd, FRAME)
        assert stale.error and not stale.injected
        assert events[-1]["op"] == "read"

    asyncio.run(run())


def test_ambiguous_anchor_and_timeout():
    async def run():
        async def rpc(**request):
            if request["op"] == "read":
                return {"elements": [BUTTON, {**BUTTON, "n": 2}]}
            raise TimeoutError

        controls = Controls(rpc, DISPLAY)
        table = await controls.wait_for(1, 400, 300)
        assert controls.anchor(parse_line("circle 70 20 10")) is None
        cmd = parse_line("press #1", elements=table)
        with pytest.raises(TimeoutError):
            await controls.execute(cmd)

    asyncio.run(run())


@pytest.mark.parametrize("allow", [True, False])
def test_gate_approves_exact_element_before_ui_automation(allow, monkeypatch, tmp_path):
    from freefall.act.interrupt import UserInputMonitor
    from freefall.act.quartz import DryRunBackend
    from freefall.providers.fake import FakeProvider
    from test_voice_local import _fake_capture

    _fake_capture(monkeypatch)
    monkeypatch.setattr("freefall.act.backend.make_input_backend", lambda live: DryRunBackend())
    monkeypatch.setattr(UserInputMonitor, "start", lambda self: self)
    monkeypatch.setattr(UserInputMonitor, "stop", lambda self: None)
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    planner = FakeProvider(script='press #1\ndone "finished"\n')
    monkeypatch.setattr("freefall.providers.get_provider", lambda *_: planner)
    events = []

    def respond(event):
        events.append(event)
        if event["type"] == "confirm":
            # An unchanged screenshot can cause a replan. Only approve the first action.
            attempts = sum(1 for e in events if e["type"] == "confirm" and e["action"])
            ui.receive(dict(id=event["id"], allow=not event["action"] or (allow and attempts == 1)))
        elif event["type"] == "uia":
            ui.receive(dict(id=event["id"], uia={"elements": [BUTTON]}))

    ui = Desktop(respond)
    ui.controls = Controls(ui.automation, DisplayGeometry(1, 0, 0, 320, 200, 1))
    asyncio.run(ui.run(dict(text="Check", provider="ollama:vision", live=True)))
    prompts = [e for e in events if e["type"] == "confirm" and e["action"]]
    assert prompts and "Next" in prompts[0]["text"]
    calls = [e for e in events if e.get("op") == "el_press"]
    assert len(calls) == int(allow)
    if allow:
        assert events.index(prompts[0]) < events.index(calls[0])


def test_provider_can_publish_more_controls_on_a_static_frame():
    async def run():
        reads = []

        async def rpc(**request):
            reads.append(request)
            return {"elements": [] if len(reads) == 1 else [BUTTON]}

        controls = Controls(rpc, DISPLAY)
        first, second = await asyncio.gather(*(controls.wait_for(1, 400, 300) for _ in range(2)))
        assert first is second and first.get(1)["title"] == "Next"
        assert len(reads) == 2
        first.t -= 10
        refreshed = await controls.wait_for(1, 400, 300)
        assert refreshed is not first and len(reads) == 3

    asyncio.run(run())


def test_selection_schema_and_literal_table_delivery(monkeypatch):
    monkeypatch.setattr("freefall.desktop_automation.PROVIDER_SETTLE_S", 0)

    async def run():
        rows = [dict(BUTTON, role="AXTextField", edit="cells", actions=["type"], ancestor="Sheet A"),
                dict(BUTTON, n=2, edit="invalid", selected=False, readable="yes", actions=["press"])]
        calls = []

        async def rpc(**request):
            calls.append(request)
            return {"elements": rows} if request["op"] == "read" else {"ok": True, "verified": True}

        controls = Controls(rpc, DISPLAY)
        table = await controls.wait_for(1, 400, 300)
        assert "edit=cells" in table.lines()[0] and "Sheet A" in table.lines()[0]
        assert "unselected" in table.lines()[1] and "edit" not in table.get(2) and "readable" not in table.get(2)
        cmd = parse_line(r'type #1 "a\tb\nc\td"', elements=table)
        assert await controls.execute(cmd) is None and controls.verified is cmd
        assert calls[-1]["text"] == "a\tb\nc\td"

    asyncio.run(run())
