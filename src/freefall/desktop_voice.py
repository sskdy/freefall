"""Short-lived voice workers. Keep raw audio off disk and bound slow consumers."""

import asyncio
import base64
from contextlib import aclosing

import httpx

from .audio.stt import LocalWhisper, normalize_language, pcm_to_wav, voice_stays_local
from .audio.vad import EnergyVAD, input_level
from .audio.winmm import BLOCK_MS, RATE, devices, microphone
from .config import DEFAULT_BASE_URLS, load_config
from .live.qwen import QwenOmniBackend

# Match the macOS speech engine's PCM format and one-reply playback budget.
MAX_REPLY = 4000
MAX_AUDIO_BYTES = RATE * 2 * 180
CHUNK_BYTES = 48 * 1024
ASR_CONNECT_SECONDS = 8
ASR_FINISH_SECONDS = 12


class BailianASR(QwenOmniBackend):
    """Use DashScope's audio transport without enabling assistant responses."""

    language = ""

    def session_update(self, system, tools):
        transcription = {"language": self.language} if self.language else {}
        return dict(type="session.update", session=dict(
            modalities=["text"], input_audio_format="pcm", sample_rate=16000,
            input_audio_transcription=transcription,
            turn_detection=dict(type="server_vad", silence_duration_ms=self.silence_ms),
        ))

    async def finish(self):
        await self._send(dict(type="session.finish"))

    async def results(self):
        seen = set()
        async for event in self._wire_events():
            kind = event["type"]
            if kind == "session.finished":
                return
            if kind in ("error", "conversation.item.input_audio_transcription.failed"):
                raise RuntimeError("百炼听写失败，请检查模型权限、网络和余额")
            if kind == "conversation.item.input_audio_transcription.completed":
                item = event.get("item_id")
                if item and item in seen:
                    continue
                if item:
                    seen.add(item)
                yield (event.get("transcript") or "").strip()
        raise RuntimeError("百炼听写连接中断")


def bailian_asr(data):
    cfg = load_config()
    if voice_stays_local(cfg):
        raise ValueError("当前配置仅允许本地语音")
    key = cfg.api_key("dashscope")
    endpoint = cfg.base_url("dashscope")
    if not key or not endpoint:
        raise ValueError("请配置百炼实时地址和密钥，可复用同地域百炼 API Key")
    backend = BailianASR("qwen3-asr-flash-realtime", api_key=key, base_url=endpoint,
                         silence_ms=cfg.live_silence_ms)
    backend.language = normalize_language(data.get("language"))
    return backend


async def stream_asr(ui, data, stop, backend):
    # Record during the handshake, but never buffer more than one connection deadline.
    queue = asyncio.Queue(maxsize=ASR_CONNECT_SECONDS * 1000 // BLOCK_MS)

    async def record():
        async with aclosing(microphone(data.get("microphone"))) as chunks:
            async for pcm in chunks:
                ui.send(dict(type="level", value=input_level(pcm)))
                if queue.full():
                    raise RuntimeError("百炼听写网络过慢，已停止录音")
                queue.put_nowait(pcm)
        raise RuntimeError("听写设备已断开")

    async def upload():
        while (pcm := await queue.get()) is not None:
            await backend.send_audio(pcm, RATE)
        await backend.finish()

    async def receive():
        async for text in backend.results():
            ui.send(dict(type="words", text=text))
        if not stop.done():
            raise RuntimeError("百炼听写提前结束")

    async def session():
        async with asyncio.timeout(ASR_CONNECT_SECONDS):
            await backend.connect("", [])
        tasks = [asyncio.create_task(upload()), asyncio.create_task(receive())]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    mic, network = asyncio.create_task(record()), asyncio.create_task(session())
    try:
        done, _ = await asyncio.wait([mic, network, stop], return_when=asyncio.FIRST_COMPLETED)
        for task in done - {stop}:
            task.result()
            raise RuntimeError("百炼听写提前结束")
        if stop.result() != {"finish": True}:
            return 1
        mic.cancel()
        await asyncio.gather(mic, return_exceptions=True)
        async with asyncio.timeout(ASR_FINISH_SECONDS):
            await queue.put(None)
            await network
        ui.send(dict(type="finished"))
        return 0
    except TimeoutError as exc:
        raise RuntimeError("百炼听写超时，请检查网络") from exc
    finally:
        mic.cancel()
        network.cancel()
        await asyncio.gather(mic, network, return_exceptions=True)
        await backend.close()


def recognizer(data):
    language = normalize_language(data.get("language"))
    if data.get("engine") == "local":
        from .audio.local_speech import LocalTranscription, problem
        from .desktop_speech import model_name

        spec = model_name(data)
        if why := problem(spec):
            raise ValueError(f"{why} · 可在设置切回 Windows 听写")
        return LocalTranscription(spec, language)
    return LocalWhisper(data.get("model", ""), data.get("url") or DEFAULT_BASE_URLS["whisper-local"], language)


async def synthesize(data, *, transport=None):
    text, voice, speed = data["text"], data["speaker"], data["speed"]
    if not (isinstance(text, str) and 0 < len(text) <= MAX_REPLY and isinstance(voice, str)
            and voice.isascii() and voice.isalpha() and len(voice) <= 32
            and type(speed) in (int, float) and 0.5 <= speed <= 2):
        raise ValueError("朗读参数无效")
    cfg = load_config()
    key = cfg.api_key("openai")
    if not key or cfg.base_url("openai").rstrip("/") != DEFAULT_BASE_URLS["openai"]:
        raise ValueError("云朗读需要单独配置官方 OpenAI 的 OPENAI_API_KEY")
    body = dict(model="gpt-4o-mini-tts", input=text, voice=voice, speed=speed, response_format="pcm")
    pcm = bytearray()
    async with asyncio.timeout(30), httpx.AsyncClient(transport=transport, trust_env=False) as client:
        async with client.stream(
            "POST", DEFAULT_BASE_URLS["openai"] + "/audio/speech",
            headers={"Authorization": f"Bearer {key}"}, json=body,
        ) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes(CHUNK_BYTES):
                if len(pcm) + len(chunk) > MAX_AUDIO_BYTES:
                    raise ValueError("朗读音频超过三分钟")
                pcm.extend(chunk)
    if not pcm or len(pcm) % 2:
        raise ValueError("朗读音频无效")
    return pcm_to_wav(bytes(pcm), RATE)


async def listen(ui, data, stop):
    engine = data["engine"]
    if engine == "bailian":
        return await stream_asr(ui, data, stop, bailian_asr(data))
    if engine not in {"windows", "whisper", "local"}:
        raise ValueError("未知听写引擎")
    stt = recognizer(data) if engine != "windows" else None
    vad = EnergyVAD(rate=RATE)
    pending = asyncio.Queue(maxsize=2)  # At most two bounded utterances behind recognition.

    def enqueue(events):
        for event in events:
            if event.kind == "end":
                if pending.full():
                    raise RuntimeError("本地识别过慢，请缩短语句")
                pending.put_nowait(event.pcm)

    async def capture():
        async with aclosing(microphone(data.get("microphone"))) as chunks:
            async for pcm in chunks:
                if stt:
                    ui.send(dict(type="level", value=input_level(pcm)))
                    enqueue(vad.feed(pcm, emit_speech=False))
                else:
                    ui.send(dict(type="pcm", pcm=base64.b64encode(pcm).decode("ascii")))

    async def recognize():
        if engine == "local":
            # Capture while the model loads so a cold start never clips the first words.
            async with asyncio.timeout(stt.timeout_s):
                await stt.warm()
        while pcm := await pending.get():
            words = await stt.transcribe(pcm, RATE)
            ui.send(dict(type="words", text=words))

    recording = asyncio.create_task(capture())
    worker = asyncio.create_task(recognize()) if stt else None
    tasks = [recording, worker] if worker else [recording]
    try:
        await asyncio.wait([stop, *tasks], return_when=asyncio.FIRST_COMPLETED)
        for task in tasks:
            if task.done():
                task.result()
                raise RuntimeError("听写意外结束")
        if stop.result() != {"finish": True}:
            return 1
        recording.cancel()
        await asyncio.gather(recording, return_exceptions=True)
        if worker:
            enqueue(vad.flush())
            async with asyncio.timeout(stt.timeout_s):
                await pending.put(None)
                await worker
        ui.send(dict(type="finished"))
        return 0
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def voice_session(ui, data, source):
    op = data["voice"]
    if op == "devices":
        ui.send(dict(type="devices", options=devices()))
        return 0
    stop = asyncio.create_task(anext(source, None))
    try:
        if op in {"catalog", "install", "remove", "verify"}:
            from .desktop_speech import manage

            return await manage(ui, data, stop)
        if op == "listen":
            return await listen(ui, data, stop)
        if op != "speak":
            raise ValueError("未知语音请求")
        speaking = asyncio.create_task(synthesize(data))
        try:
            await asyncio.wait([stop, speaking], return_when=asyncio.FIRST_COMPLETED)
            if stop.done():
                return 1
            wav = speaking.result()
            for offset in range(0, len(wav), CHUNK_BYTES):
                ui.send(dict(type="wav", data=base64.b64encode(wav[offset:offset + CHUNK_BYTES]).decode("ascii")))
            return 0
        finally:
            speaking.cancel()
            await asyncio.gather(speaking, return_exceptions=True)
    finally:
        stop.cancel()
        await asyncio.gather(stop, return_exceptions=True)
