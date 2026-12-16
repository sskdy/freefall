import json
import os

import pytest

from freefall.desktop import DEMO, model_catalog, prepare, project_env
from freefall.providers import get_provider


def test_project_config_is_scoped_and_literal(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text(
        'OPENAI_COMPATIBLE_API_KEY="test-${HOME}"\n'
        "FREEFALL_OPENAI_COMPATIBLE_BASE_URL=https://example.org/v1/\n"
        "FREEFALL_PROVIDER=openai-compatible:vision\n"
        "FREEFALL_CONFIRMATIONS=false\nFREEFALL_ALLOW_CLEARTEXT_BASE_URL=1\n",
        encoding="utf-8-sig",
    )
    monkeypatch.setenv("FREEFALL_PROVIDER", "fake:demo")
    monkeypatch.setenv("FREEFALL_CONFIRMATIONS", "true")
    monkeypatch.delenv("FREEFALL_ALLOW_CLEARTEXT_BASE_URL", raising=False)
    with project_env(path) as selected:
        assert os.getenv("FREEFALL_CONFIRMATIONS") == "true"
        assert "FREEFALL_ALLOW_CLEARTEXT_BASE_URL" not in os.environ
        catalog = model_catalog(selected)
        assert catalog["selected"] == "openai-compatible:vision"
        assert "test-" not in json.dumps(catalog)
        assert DEMO in catalog["options"]
        args, cfg = prepare({"provider": selected, "text": "test"})
        client = get_provider(cfg.provider, cfg)
        assert client.base_url == "https://example.org/v1"
        assert client.headers()["authorization"] == "Bearer test-${HOME}"
        assert not args.live
    assert os.getenv("FREEFALL_PROVIDER") == "fake:demo"


def test_missing_blank_and_reloaded_file(tmp_path):
    path = tmp_path / ".env"
    cases = [(None, DEMO), ("FREEFALL_PROVIDER=  ", DEMO), ("FREEFALL_PROVIDER=ollama:vision", "ollama:vision")]
    for content, expected in cases:
        if content is not None:
            path.write_text(content)
        with project_env(path) as selected:
            assert model_catalog(selected)["selected"] == expected


def test_realtime_settings_are_independent_of_planner(tmp_path):
    path = tmp_path / ".env"
    path.write_text(
        "FREEFALL_PROVIDER=openai-compatible:chat\n"
        "OPENAI_COMPATIBLE_API_KEY=planner-secret\n"
        "FREEFALL_LIVE_PROVIDER=qwen:voice\n"
        "DASHSCOPE_API_KEY=voice-secret\n"
        "FREEFALL_DASHSCOPE_BASE_URL=https://example.org/api-ws/v1\n"
    )
    with project_env(path) as selected:
        catalog = model_catalog(selected)
        assert catalog["selected"] == "openai-compatible:chat"
        assert catalog["live_model"] == "qwen:voice"
        assert "secret" not in json.dumps(catalog)
        _, cfg = prepare(dict(provider=selected, realtime=True, guide=True, live_model=catalog["live_model"]))
        assert cfg.api_key("dashscope") == "voice-secret"
        assert cfg.base_url("dashscope") == "https://example.org/api-ws/v1"


@pytest.mark.parametrize(
    "origin, destination, shared",
    [
        ("dashscope.aliyuncs.com", "dashscope.aliyuncs.com", True),
        ("dashscope-intl.aliyuncs.com", "dashscope-intl.aliyuncs.com", True),
        ("dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com", False),
        ("example.org", "example.org", False),
        ("ws-team.cn-beijing.maas.aliyuncs.com", "dashscope.aliyuncs.com", False),
        ("dashscope.aliyuncs.com", "llm-test.cn-beijing.maas.aliyuncs.com", True),
        ("dashscope-intl.aliyuncs.com", "ws-team.ap-southeast-1.maas.aliyuncs.com", True),
        ("dashscope.aliyuncs.com", "trial.cn-beijing.maas.aliyuncs.com", False),
        ("ws-team.cn-beijing.maas.aliyuncs.com", "ws-team.cn-beijing.maas.aliyuncs.com", True),
        ("ws-other.cn-beijing.maas.aliyuncs.com", "ws-team.cn-beijing.maas.aliyuncs.com", False),
        ("example.org", "llm-test.cn-beijing.maas.aliyuncs.com", False),
        ("dashscope.aliyuncs.com", "llm-test.cn-beijing.maas.aliyuncs.com.example.org", False),
        ("dashscope.aliyuncs.com", "llm-test.ap-southeast-1.maas.aliyuncs.com", False),
        ("dashscope.aliyuncs.com", "llm-test.cn-beijing.maas.aliyuncs.com:8443", False),
    ],
)
def test_bailian_shared_key_scope(tmp_path, monkeypatch, origin, destination, shared):
    from freefall.live import make_backend

    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    path = tmp_path / ".env"
    path.write_text(
        f"FREEFALL_OPENAI_COMPATIBLE_BASE_URL=https://{origin}/compatible-mode/v1\n"
        "OPENAI_COMPATIBLE_API_KEY=test-planner-secret\n"
        f"FREEFALL_DASHSCOPE_BASE_URL=https://{destination}/api-ws/v1\n"
        "FREEFALL_PROVIDER=openai-compatible:vision\n"
    )
    with project_env(path) as selected:
        _, cfg = prepare(dict(provider=selected, realtime=True, guide=True, live_model="qwen:voice"))
        assert bool(cfg.api_key("dashscope")) == shared
        if shared:
            backend = make_backend("qwen:voice", cfg)
            assert backend._key == cfg.api_key("openai-compatible")
            assert backend.url() == f"wss://{destination}/api-ws/v1/realtime?model=voice"
        assert "secret" not in json.dumps(model_catalog(selected))
    assert not os.getenv("DASHSCOPE_API_KEY")


@pytest.mark.parametrize("bad", ["not-a-model", "unknown:other", "openai-compatible:"])
def test_invalid_model_is_not_echoed(tmp_path, bad):
    path = tmp_path / ".env"
    path.write_text(f"FREEFALL_PROVIDER={bad}")
    with pytest.raises(ValueError) as error, project_env(path):
        pass
    assert bad not in str(error.value)
