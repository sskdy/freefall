"""Release maintainer only. The private seed stays protected by Windows DPAPI."""

import argparse
import base64
import json
import os
import xml.etree.ElementTree as ET
from pathlib import Path

import pythoncom
import win32crypt
from win32com.client import Dispatch
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from freefall import update
from freefall.desktop_update import CHANNEL, make_manifest


def validate_installer(path, version):
    packaging = Path(__file__).resolve().parents[1] / "clients/windows/packaging/WindowsDesktop.wxs"
    package = ET.parse(packaging).find("{*}Package")
    installer = Dispatch("WindowsInstaller.Installer")
    db = installer.OpenDatabase(str(path.resolve()), 0)
    view = db.OpenView("SELECT `Property`, `Value` FROM `Property`")
    view.Execute(None)
    properties = {}
    while row := view.Fetch():
        # Windows Installer exposes StringData as an indexed property, not a method.
        record = row._oleobj_
        field = record.GetIDsOfNames("StringData")
        name, value = (record.Invoke(field, 0, pythoncom.DISPATCH_PROPERTYGET, True, i) for i in (1, 2))
        properties[name] = value
    view.Close()
    if (properties["ProductVersion"] != version or properties["ProductName"] != package.attrib["Name"]
            or properties["UpgradeCode"].strip("{}").upper() != package.attrib["UpgradeCode"].upper()):
        raise ValueError("Wrong product, upgrade identity or version")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--init", action="store_true")
    parser.add_argument("--version")
    parser.add_argument("--msi", type=Path)
    args = parser.parse_args()
    secret = Path(os.environ["LOCALAPPDATA"]) / "FreefallRelease" / "windows-ed25519.dpapi"
    if args.init:
        if CHANNEL.keys_file.exists() or secret.exists():
            parser.error("Refusing to replace an existing signing identity")
        key = Ed25519PrivateKey.generate()
        secret.parent.mkdir(exist_ok=True)
        with secret.open("xb") as out:
            out.write(win32crypt.CryptProtectData(key.private_bytes_raw(), "Freefall Windows releases", None, None, None, 1))
        public = base64.b64encode(key.public_key().public_bytes_raw()).decode()
        with CHANNEL.keys_file.open("x", encoding="ascii") as out:
            json.dump(dict(schema=1, keys=[dict(id="windows-1", ed25519=public)]), out, indent=2)
            out.write("\n")
        return
    if not args.msi or not args.version:
        parser.error("--msi and --version are required")
    validate_installer(args.msi, args.version)
    raw = make_manifest(args.msi, args.version)
    seed = win32crypt.CryptUnprotectData(secret.read_bytes(), None, None, None, 1)[1]
    signature = base64.b64encode(Ed25519PrivateKey.from_private_bytes(seed).sign(raw))
    update.verify_signature(raw, signature, update.load_keys(CHANNEL.keys_file))
    args.msi.with_name(update.MANIFEST_NAME).write_bytes(raw)
    args.msi.with_name(update.SIGNATURE_NAME).write_bytes(signature)


if __name__ == "__main__":
    main()
