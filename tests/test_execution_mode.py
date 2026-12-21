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
        assert args.execution_mode == mode and args.smart and args.decision_provider == cfg.provider
        assert cfg.confirmations and cfg.risk_threshold > 0 and not cfg.risk_fast_path
    args, cfg = prepare(request(execution_mode="cautious"))
    assert not args.smart and cfg.risk_threshold == 0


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


@pytest.mark.parametrize("mode", ["smart", "autonomous"])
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
    assert assess("autonomous", "draft", 'type "hello"', under="Password") == "confirm"


def test_autonomous_loop_replans_and_only_interrupts_for_sensitive_steps(monkeypatch):
    from brain_host import as_brain_host
    from freefall.act.executor import Executor
    from freefall.act.quartz import DryRunBackend
    from freefall.brain import BrainConfig
    from freefall.capture.ring import FrameRing
    from freefall.clock import SessionClock
    from freefall.decide.fake import FakeDecider
    from freefall.decide.structured import StructuredDecider
    from freefall.desktop_actions import DesktopBrain, DesktopDecider
    from freefall.providers.fake import FakeProvider
    from freefall.safety.killswitch import KillSwitch
    from freefall.types import DisplayGeometry

    as_brain_host(monkeypatch, "windows")
    prompts = []

    async def decline(command, verdict):
        prompts.append(command.raw)
        return False

    review = FakeProvider(script='{"answers":[{"name":"risk","score":0},'
                                 '{"name":"scope","choice":"draft"}]}')
    gate = DesktopGate(DesktopDecider(StructuredDecider(review)), live=True, execution_mode="autonomous",
                       task="Prepare a draft", confirm=decline, platform="windows")
    clock, ring, stop = SessionClock(), FrameRing(), KillSwitch()
    display = DisplayGeometry(1, 0, 0, 800, 600, 1)
    ring.push(Frame(b"jpeg", 800, 600, clock.now(), display=display))
    planner = FakeProvider(script=['click 10 20\nclick 90 90\n', 'type "draft"\n', 'press enter\n'])
    brain = DesktopBrain(
        provider=planner, decider=FakeDecider(), ring=ring, clock=clock, killswitch=stop, gate=gate,
        executor=Executor(DryRunBackend(), clock, stop, live=True),
        config=BrainConfig(max_turns=3, dry_run=False, early_done_threshold=None, replan_check=False,
                           platform="windows", app_response_timeout_s=0.05), printer=lambda _: None,
    )
    result = asyncio.run(brain.run("Prepare a draft"))
    assert [t.command for t in result.timings if t.extra.get("injected")] == ["click 10 20", 'type "draft"']
    assert prompts == ["press enter"]
