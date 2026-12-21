"""Window-scoped WPF sessions may deliver input only while their exact target is active."""

import asyncio
from types import SimpleNamespace

import pytest

from freefall.act.executor import Executor
from freefall.clock import SessionClock
from freefall.commands import Command
from freefall.desktop import Desktop, prepare
from freefall.safety import KillSwitch
from freefall.window_focus import WindowFocus
from freefall.window_session import WindowId, WindowTarget


def target(hwnd):
    return WindowTarget(WindowId(hwnd, 2, 3, 4), (0, 0, 640, 480))


def test_pause_before_prompt_and_again_before_delivery():
    async def scenario():
        window = target(1)
        source = SimpleNamespace(revision=0, target=window)
        active = None
        checked = asyncio.Event()

        def current():
            checked.set()
            return active

        events = []
        ui = Desktop(events.append)
        executor = Executor(None, SessionClock(), live=True)
        ui.focus = executor.focus = WindowFocus(lambda: (source.target, source.revision), executor.killswitch, 3, current)
        prompt = asyncio.create_task(ui.ask("confirm", action=True))
        await checked.wait()
        assert not events
        active = 1
        while not events:
            await asyncio.sleep(0.01)
        assert events[0]["type"] == "confirm"
        active = 2  # Same process, different top-level window.
        ui.receive(dict(id=events[0]["id"], allow=True))
        assert await prompt
        calls = []

        async def apply(cmd):
            calls.append(cmd)

        executor.elements = SimpleNamespace(execute=apply)
        cmd = Command("el_press", {}, "press #1")
        checked.clear()
        pending = asyncio.create_task(executor.execute(cmd, None))
        await checked.wait()
        assert not pending.done() and not calls
        active = 1
        assert (await pending).injected
        assert calls == [cmd]

    asyncio.run(asyncio.wait_for(scenario(), 3))


@pytest.mark.parametrize("change", ["stop", "switch", "reuse", "move", "revision"])
def test_paused_work_cannot_migrate_or_outlive_stop(change):
    async def scenario():
        source = SimpleNamespace(revision=0, target=target(1))
        switch = KillSwitch()
        active = 2
        focus = WindowFocus(lambda: (source.target, source.revision), switch, 2, lambda: active)
        pending = asyncio.create_task(focus.wait())
        await asyncio.sleep(0)
        assert not pending.done()
        if change == "stop":
            switch.trigger("stop")
        elif change == "switch":
            source.target = target(2)
        elif change == "reuse":
            source.target = WindowTarget(WindowId(1, 2, 3, 5), source.target.bounds)
        elif change == "revision":
            source.revision += 1
        else:
            source.target = WindowTarget(source.target.identity, (10, 0, 650, 480))
        active = source.target.identity.hwnd
        assert not await pending

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_focus_timeout_prevents_late_execution():
    switch = KillSwitch()
    focus = WindowFocus(lambda: (target(1), None), switch, 0, lambda: None)
    assert not asyncio.run(focus.wait())
    assert switch.stopped


def test_window_policy_is_typed_and_scoped():
    request = dict(provider="ollama:test", text="test", policy=dict(foreground=True))
    assert not prepare(request)[0].foreground
    request.update(window=vars(target(1).identity))
    assert prepare(request)[0].foreground
    with pytest.raises(ValueError):
        prepare(dict(request, policy=dict(foreground="false")))
