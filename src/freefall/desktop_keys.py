"""Opt-in generic credentials, bound to one model at one configured endpoint."""

from __future__ import annotations

import hashlib
import json
import os

from .cli import _key_vendor
from .config import Config, split_spec
from .providers import VENDORS


def _binding(cfg):
    vendor, model = split_spec(cfg.provider)
    if vendor not in VENDORS or not model:
        raise ValueError("请先选择或填写模型 vendor:model")
    key_vendor = _key_vendor(cfg.provider) or vendor
    endpoint_vendor = key_vendor
    if VENDORS[vendor] == "openai_compatible":
        endpoint_vendor = vendor
        if vendor not in cfg.key_envs:
            key_vendor = "openai-compatible"
    endpoint = cfg.base_url(endpoint_vendor)
    if key_vendor not in cfg.key_envs or not endpoint:
        raise ValueError("此模型不支持保存 API Key")
    return key_vendor, endpoint


def credential_name(cfg: Config) -> str:
    vendor, url = _binding(cfg)
    identity = json.dumps([cfg.provider.strip(), url], ensure_ascii=False).encode()
    return f"Freefall/Desktop/{vendor}/{hashlib.sha256(identity).hexdigest()}"


def update_key(cfg, operation, key):
    import win32cred

    target = credential_name(cfg)
    if operation == "forget":
        win32cred.CredDelete(target, win32cred.CRED_TYPE_GENERIC, 0)
    elif operation == "save" and isinstance(key, str) and key.strip():
        win32cred.CredWrite(
            {
                "Type": win32cred.CRED_TYPE_GENERIC,
                "TargetName": target,
                "UserName": "Freefall",
                "CredentialBlob": key.strip().encode("utf-16-le"),
                "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE,
            },
            0,
        )
    else:
        raise ValueError("请输入要保存的 API Key")


def use_key(cfg, key, *, saved):
    if not key and saved:
        import win32cred

        try:
            item = win32cred.CredRead(credential_name(cfg), win32cred.CRED_TYPE_GENERIC, 0)
        except Exception as exc:
            import winerror

            if getattr(exc, "winerror", None) != winerror.ERROR_NOT_FOUND:
                raise
        else:
            key = item["CredentialBlob"].decode("utf-16-le")
    if key:
        vendor, _ = _binding(cfg)
        # Do not overwrite any user-configured environment variable.
        cfg.set_key_env(vendor, "FREEFALL_DESKTOP_KEY")
        os.environ["FREEFALL_DESKTOP_KEY"] = key.strip()
    required = _key_vendor(cfg.provider)
    if required and not cfg.api_key(required):
        raise ValueError(f"Missing API key for {required}")
