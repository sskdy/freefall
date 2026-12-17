"""Minimal checkout for the MSI staging tests, independent of Rust and .NET."""

import shutil
from pathlib import Path


def stage_checkout(root):
    windows = Path("clients/windows")
    script = windows / "packaging/build-msi.ps1"
    (root / script).parent.mkdir(parents=True)
    shutil.copyfile(Path(__file__).resolve().parents[1] / script, root / script)
    client = root / "clients/target/release/freefall-windows.exe"
    client.parent.mkdir(parents=True)
    client.write_bytes(b"fixture")
    # Exercise the real staging script and its output-directory contract.
    # The WPF compiler, like cargo, is not required on non-Windows CI hosts.
    build = root / windows / "desktop/build.ps1"
    build.parent.mkdir()
    build.write_text(
        'param([Parameter(Mandatory)][string]$OutputDirectory)\n'
        '[IO.File]::WriteAllText((Join-Path $OutputDirectory "Freefall.exe"), "desktop")\n',
        encoding="utf-8",
    )
    return client
