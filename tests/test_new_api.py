import asyncio
import json
import os

import httpx
import pytest

from freefall.desktop import prepare, project_env
from freefall.desktop_voice import bailian_asr
from freefall.live import qwen
from freefall.providers import get_provider
from freefall.providers.base import Message


def gateway(tmp_path, url="https://gateway.example/team/v1/", key="test-only"):
    path = tmp_path / ".env"
    path.write_text(
        "FREEFALL_NEW_API=1\nFREEFALL_PROVIDER=openai-compatible:custom-alias\n"
        f"FREEFALL_OPENAI_COMPATIBLE_BASE_URL={url}\nOPENAI_COMPATIBLE_API_KEY={key}\n"
        "FREEFALL_DASHSCOPE_BASE_URL=https://previous.example/api-ws/v1\n"
        "DASHSCOPE_API_KEY=stale\n", encoding="utf-8"
    )
    return project_env(path)


def test_gateway_routes_and_restores(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "outer")
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated")
    original = httpx.AsyncClient

    def respond(request):
        assert str(request.url) == "https://gateway.example/team/v1/responses"
        assert request.headers["authorization"] == "Bearer test-only"
        payload = json.loads(request.content)
        assert payload["model"] == "custom-alias" and payload["store"] is False
        assert payload["input"][0]["role"] == "user"
        return httpx.Response(200, text='data: {"type":"response.output_text.delta","delta":"ok"}\n\n'
                                        'data: {"type":"response.completed","response":{}}\n\n')

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(respond), **kw))
    with gateway(tmp_path) as selected:
        _, cfg = prepare({"provider": selected, "text": "test"})
        client = get_provider(selected, cfg)
        assert client.name == selected

        async def stream():
            return [s async for s in client.stream([Message("user", "hello")])]

        assert asyncio.run(stream()) == ["ok"]
        for backend in (qwen.create("live-model", cfg), bailian_asr({})):
            assert backend._key == "test-only"
            assert backend.url() == "wss://gateway.example/team/v1/realtime?model=" + backend.model
        _, other = prepare({"provider": selected, "text": "test", "endpoint": "https://other.example/v1"})
        assert "authorization" not in get_provider(selected, other).headers()
    assert os.getenv("DASHSCOPE_API_KEY") == "outer"


@pytest.mark.parametrize("url,key", [
    ("", "test-only"), ("https://gateway.example/v1", ""), ("https://gateway.example/v1?token=bad", "test-only"),
    ("http://remote.example/v1", "test-only"), ("https://gateway.example/v1/responses", "test-only"),
])
def test_invalid_gateway(tmp_path, url, key):
    with pytest.raises(ValueError), gateway(tmp_path, url, key):
        pass


def test_local_gateway(tmp_path):
    with gateway(tmp_path, "http://127.0.0.1:3000/v1"):
        assert bailian_asr({}).url().startswith("ws://127.0.0.1:3000/v1/realtime?")


def test_private_http_requires_exact_grant(tmp_path):
    from freefall.config import check_base_url

    base = "http://10.11.12.13:3210/v1"
    path = tmp_path / ".env"
    gateway(tmp_path, base)
    with pytest.raises(ValueError), project_env(path):
        pass
    with path.open("a") as out:
        out.write(f"FREEFALL_NEW_API_HTTP_ENDPOINT={base}\n")
    with project_env(path):
        assert bailian_asr({}).url().startswith("ws://10.11.12.13:3210/v1/realtime?")
        for other in [base + "/other", base.replace("3210", "3211"), base.replace(".13:", ".14:")]:
            with pytest.raises(ValueError):
                check_base_url("dashscope", other)
        with pytest.raises(ValueError):
            check_base_url("openai", base)
    with pytest.raises(ValueError):
        check_base_url("dashscope", base)
