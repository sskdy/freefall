import asyncio

import pytest

from freefall.commands import parse_line
from freefall.decide.base import Answer
from freefall.desktop import prepare
from freefall.desktop_actions import DesktopGate
from freefall.types import Frame


def request(**changes):
    return dict({"live": True, "text": "Prepare a draft", "provider": "ollama:vision",
                 "execution_mode": "autonomous"}, **changes)


@pytest.mark.parametrize("changes", [
    {"execution_mode": "all"}, {"execution_mode": True}, {"policy": {"strict": True}},
    {"local_only": True}, {"brain_url": "ws://localhost:8000"}, {"live": False},
    {"navigation": True}, {"policy": {"drive": False}}, {"replay": True},
])
def test_incompatible_grants(changes):
    with pytest.raises(ValueError):
        prepare(request(**changes))


@pytest.mark.parametrize("mode", ["smart", "autonomous"])
def test_task_request(mode):
    for scope in ({}, dict(live=False, background=True, uia=True,
                           window=dict(pid=1, hwnd=2, started=3, thread=4))):
        args, cfg = prepare(request(execution_mode=mode, **scope))
        assert args.execution_mode == mode and not cfg.risk_fast_path
        if mode == "autonomous":
            assert not args.smart and not args.decision_provider
            assert not cfg.confirmations and cfg.risk_check == "off"
        else:
            assert args.smart and args.decision_provider == cfg.provider
            assert cfg.confirmations and cfg.risk_threshold > 0
    args, cfg = prepare(request(execution_mode="cautious"))
    assert not args.smart and cfg.risk_threshold == 0


def test_autonomous_observation_budget(monkeypatch):
    from freefall.config import DRIVE_MAX_TURNS

    monkeypatch.setenv("FREEFALL_MAX_TURNS", "0")
    assert prepare(request())[1].turns_for("drive") > DRIVE_MAX_TURNS
    assert prepare(request(execution_mode="cautious"))[1].turns_for("drive") == DRIVE_MAX_TURNS
    monkeypatch.setenv("FREEFALL_MAX_TURNS", "7")
    assert prepare(request())[1].turns_for("drive") == 7


class Reviewer:
    name = "structured:test"

    def __init__(self, category, score=0):
        self.category, self.score = category, score

    async def decide(self, questions, **kwargs):
        assert kwargs["state"]["user_task"] == "Prepare a draft"
        if self.category == "offline":
            raise TimeoutError
        risk, scope = questions
        return [Answer(risk.name, risk.kind, score=self.score),
                Answer(scope.name, scope.kind, choice=self.category)]


def assess(mode, category, line, *, score=0, image=True, **kw):
    gate = DesktopGate(Reviewer(category, score), live=True, execution_mode=mode,
                       task="Prepare a draft", fast_path=False)
    frame = Frame(b"jpeg", 100, 100, 0) if image else None
    return asyncio.run(gate.assess(parse_line(line), frame, **kw)).action


@pytest.mark.parametrize("mode", ["smart"])
def test_sensitive_or_unverified_actions_ask(mode):
    assert assess(mode, "navigate", "click 10 20") == "allow"
    assert assess(mode, "navigate", "click 10 20", under="Delete account") == "confirm"
    assert assess(mode, "navigate", "click 10 20", score=4) == "confirm"
    assert assess(mode, "navigate", "click 10 20", image=False) == "confirm"
    assert assess(mode, "navigate", "click 10 20", held=("control",)) == "confirm"
    for category in ("offline", "ask", None):
        assert assess(mode, category, "click 10 20") == "confirm"


def test_draft_scope_and_repeatable_actions():
    async def run():
        gate = DesktopGate(Reviewer("draft"), live=True, execution_mode="autonomous",
                           task="Prepare a draft", fast_path=False)
        for line in ('type "draft"', 'type "more"', 'scroll 10 20 0 100'):
            assert (await gate.check(parse_line(line), Frame(b"jpeg", 100, 100, 0))).action == "allow"
    asyncio.run(run())
    assert assess("smart", "draft", 'type "hello"') == "confirm"


@pytest.mark.parametrize("stale_count,refresh", [(0, True), (1, True), (3, True), (1, False)])
def test_autonomous_loop_no_review_or_prompts(monkeypatch, stale_count, refresh):
    from brain_host import as_brain_host
    from freefall.act.executor import Executor
    from freefall.act.quartz import DryRunBackend
    from freefall.brain import BrainConfig
    from freefall.capture.ring import FrameRing
    from freefall.clock import SessionClock
    from freefall.decide.fake import FakeDecider
    from freefall.desktop_actions import DesktopBrain
    from unittest.mock import AsyncMock
    from freefall.providers.fake import FakeProvider
    from freefall.safety.killswitch import KillSwitch
    from freefall.types import DisplayGeometry

    as_brain_host(monkeypatch, "windows")
    prompts = []

    async def decline(command, verdict):
        prompts.append(command.raw)
        return False

    review = AsyncMock()
    gate = DesktopGate(review, live=True, execution_mode="autonomous",
                       task="Prepare a draft", confirm=decline, platform="windows")
    clock, ring, stop = SessionClock(), FrameRing(), KillSwitch()
    display = DisplayGeometry(1, 0, 0, 800, 600, 1)
    ring.push(Frame(b"jpeg", 800, 600, clock.now(), display=display))
    script = ['click 10 20\nclick 90 90\n', 'type "skydive可以干什么"\n', 'press enter\n']
    failed = []
    if stale_count:
        from freefall.act.executor import ExecResult
        execute = Executor.execute

        async def dispatch(self, cmd, frame):
            if cmd.verb == "scroll" and len(failed) < stale_count:
                failed.append(frame.t)
                if refresh:
                    asyncio.get_running_loop().call_later(
                        0.05, lambda: ring.push(Frame(b"new", 800, 600, clock.now(), display=display)))
                return ExecResult(cmd, error="stale_target")
            if failed:
                assert frame.t > failed[-1]
            return await execute(self, cmd, frame)

        monkeypatch.setattr(Executor, "execute", dispatch)
        script += ['scroll 10 20 0 160\nclick 90 90\ndone "early"\n'] * stale_count
        script += ['scroll 100 180 0 120\n', 'click 40 50\n']
    planner = FakeProvider(script=script)
    brain = DesktopBrain(
        provider=planner, decider=FakeDecider(), ring=ring, clock=clock, killswitch=stop, gate=gate,
        executor=Executor(DryRunBackend(), clock, stop, live=True),
        config=BrainConfig(max_turns=len(script), dry_run=False, early_done_threshold=None, replan_check=False,
                           platform="windows", app_response_timeout_s=0.05), printer=lambda _: None,
    )
    if not refresh:
        brain.refresh_timeout_s = 0
    result = asyncio.run(brain.run("Prepare a draft"))
    assert not result.error, result.error
    expected = ["click 10 20", 'type "skydive可以干什么"', "press enter"]
    if not refresh or stale_count > brain.max_stale_replans:
        assert result.status == "stopped"
    elif stale_count:
        expected += ["scroll 100 180 0 120", "click 40 50"]
    assert len(failed) == stale_count
    assert brain.stale_replans == min(stale_count, brain.max_stale_replans)
    assert [t.command for t in result.timings if t.extra.get("injected")] == expected
    assert not prompts
    review.decide.assert_not_called()
