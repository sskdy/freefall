"""One-shot WPF update worker. Never reads project credentials or test feed overrides."""

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import update

CHANNEL = update.Feed(repo="sskdy/freefall", tag_prefix="windows-",
                      keys_file=Path(__file__).with_name("windows_update_keys.json"))
PLATFORM = "windows-x64"


def installer_name(version):
    return f"Freefall-Windows-{version}-x64.msi"


def make_manifest(msi: Path, version: str) -> bytes:
    update.parse_version(version)
    if msi.name != installer_name(version):
        raise ValueError("Installer name must match the release version")
    tag = f"{CHANNEL.tag_prefix}v{version}"
    with msi.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    asset = dict(name=msi.name, size=msi.stat().st_size, sha256=digest, publisher=None)
    raw = json.dumps(dict(schema=1, version=version, tag=tag, published=datetime.now(timezone.utc).isoformat(),
                          notes_url=f"{CHANNEL.releases_page}/tag/{tag}", assets={PLATFORM: asset})).encode()
    update.parse_manifest(raw, CHANNEL.tag_prefix)
    return raw


def emit(**data):
    print(json.dumps(data), flush=True)


def main(current, version=None, directory=None):
    if version is None:
        result = update.check(current, PLATFORM, CHANNEL)
    else:
        result = update.download(current, directory, PLATFORM, CHANNEL, expected_version=version,
                                 progress=lambda n, total: emit(progress=n * 100 // total))
    asset = result.get("asset", {})
    if asset and asset["name"] != installer_name(result["version"]):
        raise update.UpdateError("Unexpected Windows installer name.")
    emit(status=result["status"], version=result.get("version"), notes=result.get("notes") or "",
         digest=asset.get("sha256"), path=result.get("path"), message=result.get("message"))


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (OSError, update.UpdateError) as exc:
        emit(status="error", message=str(exc))
