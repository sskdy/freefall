"""Qwen Omni realtime backend (Alibaba Model Studio, qwen3.8-omni-flash-realtime).

Set FREEFALL_LIVE_PROVIDER=qwen:<model> and FREEFALL_DASHSCOPE_BASE_URL
to the workspace's HTTPS base ending in /api-ws/v1 for Qwen 3.8.

The DashScope realtime endpoint follows the OpenAI Realtime event shape
(session.update, input_audio_buffer.append, response.*), with two documented
differences handled here:

- images go in with `input_image_buffer.append` (raw base64 JPEG, at most
  2 per second, only after some audio has been appended), not as
  conversation items;
- output deltas use response.text.delta and response.audio.delta.
"""

from __future__ import annotations

import asyncio
import base64

from ..types import Frame
from .openai import OpenAIRealtimeBackend

DEFAULT_BASE_URL = "https://dashscope-intl.aliyuncs.com/api-ws/v1"
REGIONAL_HOSTS = {
    "cn-beijing": "dashscope.aliyuncs.com",
    "ap-southeast-1": "dashscope-intl.aliyuncs.com",
}


class QwenOmniBackend(OpenAIRealtimeBackend):
    max_outstanding_calls = 64  # Match the Live agent's replay window.
    max_fps = 1.0
    frame_per_utterance = True
    audio_rate = 16_000
    prefers_crops = False
    vendor = "qwen"
    function_call_event = "response.function_call_arguments.done"
    transcript_events = ("response.text.delta", "response.audio_transcript.delta")
    audio_event = "response.audio.delta"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.audio_started = asyncio.Event()
        self._batches: dict[str, set[str]] = {}

    async def _wire_events(self):
        # Arguments can finish before the turn is committed. Wait for the
        # terminal response before exposing a call (including a UI action).
        pending = {}
        async for event in super()._wire_events():
            kind = event.get("type")
            if kind == "response.created":
                pending.clear()
            elif kind == self.function_call_event:
                cid = event.get("call_id")
                if not isinstance(cid, str) or not cid:
                    raise ValueError("Missing realtime tool call id")
                if len(pending) + len(self._batches) >= self.max_outstanding_calls:
                    raise ValueError("Too many outstanding realtime calls")
                pending[cid] = event
                continue
            elif kind == "response.done":
                yield event
                if (event.get("response") or {}).get("status") == "completed":
                    batch = set(pending)
                    for cid in pending:
                        self._batches[cid] = batch
                    for call in pending.values():
                        yield call
                pending.clear()
                continue
            yield event

    async def send_tool_result(self, call_id, name, result):
        # Parallel tool results for one turn must only start one continuation.
        await self._post_tool_output(call_id, result)
        batch = self._batches.pop(call_id, None)
        if batch:
            batch.discard(call_id)
            if batch:
                return
        await self._send({"type": "response.create"})

    def session_update(self, system: str, tools) -> dict:
        session = {
            "modalities": ["text", "audio"] if self.speak else ["text"],
            "instructions": system,
            "input_audio_format": "pcm16",
            "turn_detection": {"type": "server_vad", "silence_duration_ms": self.silence_ms},
            "input_audio_transcription": {"model": "qwen3-asr-flash-realtime"},
        }
        if tools:
            session["tools"] = [
                {"type": "function", "name": t.name, "description": t.description, "parameters": t.parameters}
                for t in tools
            ]
        return {"type": "session.update", "session": session}

    async def send_audio(self, pcm: bytes, rate: int) -> None:
        from .base import resample_pcm16

        await self._send(
            {"type": "input_audio_buffer.append", "audio": base64.b64encode(resample_pcm16(pcm, rate, 16000)).decode()}
        )
        self.audio_started.set()

    async def send_frame(self, frame: Frame, note: str = "") -> bool:
        await self.audio_started.wait()
        await self._send({"type": "input_image_buffer.append", "image": frame.b64()})
        self.frames_sent += 1
        return True


def create(model: str, config, **kw) -> QwenOmniBackend:
    return QwenOmniBackend(
        model or "qwen3.8-omni-flash-realtime",
        api_key=config.api_key("dashscope"),
        base_url=config.base_url("dashscope") or DEFAULT_BASE_URL,
        **kw,
    )
