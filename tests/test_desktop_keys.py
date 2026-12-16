"""No real user credentials are needed by these tests."""

import sys

import pytest

from freefall.config import Config
from freefall.desktop_keys import credential_name, update_key, use_key


def test_credential_binding(monkeypatch):
    cfg = Config(provider="openai-compatible:local-vision")
    key = credential_name(cfg)
    assert key != credential_name(Config(provider="openai-compatible:other"))
    monkeypatch.setenv("FREEFALL_OPENAI_COMPATIBLE_BASE_URL", "http://localhost:14444/v1")
    assert key != credential_name(cfg)
    assert "localhost" not in key and "local-vision" not in key


@pytest.mark.parametrize("spec", ["fake:demo", "missing:model", "openai:"])
def test_invalid_key_target(spec):
    with pytest.raises(ValueError):
        credential_name(Config(provider=spec))


def test_saved_key_never_sent_to_ui_or_reused_across_endpoints(monkeypatch):
    db = {}

    class Vault:
        CRED_TYPE_GENERIC = 1
        CRED_PERSIST_LOCAL_MACHINE = 2

        @staticmethod
        def CredWrite(item, flags):
            db[item["TargetName"]] = item

        @staticmethod
        def CredRead(name, kind, flags):
            return db[name]

        @staticmethod
        def CredDelete(name, kind, flags):
            del db[name]

    monkeypatch.setitem(sys.modules, "win32cred", Vault)
    monkeypatch.delenv("FREEFALL_DESKTOP_KEY", raising=False)
    monkeypatch.setenv("FREEFALL_DESKTOP_KEY", "")
    cfg = Config(provider="openai:vision")
    update_key(cfg, "save", "sample-secret")
    assert "sample-secret" not in str(db.keys())
    use_key(cfg, "", saved=True)
    assert cfg.api_key("openai") == "sample-secret"
    use_key(cfg, "only-once", saved=True)
    assert cfg.api_key("openai") == "only-once"
    update_key(cfg, "forget", "")
    assert not db
