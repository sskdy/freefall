import asyncio
from types import SimpleNamespace

import pytest

from freefall import desktop_voice as voice


def test_bailian_finish_drains_and_deduplicates(monkeypatch):
    async def run():
        stop = asyncio.get_running_loop().create_future()
        sent, events = [], []
        done = asyncio.Event()

        async def microphone(_):
            yield bytes(2400)
            stop.set_result({"finish": True})
            await asyncio.Event().wait()

        class Fake:
            async def connect(self, *args):
                await asyncio.sleep(.01)

            async def send_audio(self, pcm, rate):
                sent.append((len(pcm), rate))

            async def finish(self):
                done.set()

            async def results(self):
                await done.wait()
                yield "飞书 7264"

            async def close(self):
                sent.append("closed")

        monkeypatch.setattr(voice, "microphone", microphone)
        assert await voice.stream_asr(SimpleNamespace(send=events.append), {}, stop, Fake()) == 0
        assert sent == [(2400, voice.RATE), "closed"]
        assert events[-2:] == [dict(type="words", text="飞书 7264"), dict(type="finished")]
    asyncio.run(run())


def test_bailian_no_local_override(monkeypatch):
    monkeypatch.setattr(voice, "load_config", lambda: SimpleNamespace(stt="whisper-local:base"))
    with pytest.raises(ValueError, match="本地"):
        voice.bailian_asr({})


def test_bailian_final_only():
    async def run():
        backend = voice.BailianASR("demo", api_key="unused")
        async def events():
            yield dict(type="conversation.item.input_audio_transcription.text", text="半句")
            for _ in range(2):
                yield dict(type="conversation.item.input_audio_transcription.completed", item_id="one", transcript="完成")
            yield dict(type="session.finished")
        backend._wire_events = events
        assert [v async for v in backend.results()] == ["完成"]
    asyncio.run(run())


@pytest.mark.parametrize("cancel", [True, False])
def test_cancel_or_disconnect_closes_without_submitting(monkeypatch, cancel):
    async def run():
        stop = asyncio.get_running_loop().create_future()
        closed = asyncio.Event()
        events = []

        async def mic(_):
            yield bytes(2400)
            await asyncio.Event().wait()

        class Backend:
            async def connect(self, *_):
                if cancel:
                    stop.set_result(None)
                    await asyncio.Event().wait()
                raise ConnectionError("offline")

            async def close(self):
                closed.set()

        monkeypatch.setattr(voice, "microphone", mic)
        call = voice.stream_asr(SimpleNamespace(send=events.append), {}, stop, Backend())
        if cancel:
            assert await call == 1
        else:
            with pytest.raises(ConnectionError):
                await call
        assert closed.is_set()
        assert all(event["type"] == "level" for event in events)

    asyncio.run(asyncio.wait_for(run(), 2))
