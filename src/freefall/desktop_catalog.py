"""Read Windows AppsFolder metadata in an isolated, time-limited process."""

import json
import sys
from pathlib import Path


def choose(entries, name):
    targets = {(kind, path) for label, kind, path in entries if label.casefold() == name.casefold()}
    if len(targets) > 1:
        raise ValueError("多个已安装应用同名，请使用注册的程序名")
    return next(iter(targets), None)


def installed(name):
    from win32com.client import Dispatch

    folder = Dispatch("Shell.Application").NameSpace("shell:AppsFolder")
    for item in folder.Items():
        label = item.Name
        if not label or label.casefold() != name.casefold():
            continue
        raw = item.ExtendedProperty("System.Link.TargetParsingPath")
        if raw:
            path = Path(raw)
            if path.drive.startswith("\\") or not path.is_absolute() or path.suffix.lower() != ".exe":
                continue
            if path.is_file():
                path = path.resolve()
                if not path.drive.startswith("\\") and path.suffix.lower() == ".exe":
                    yield label, "app", str(path)
        elif item.Path and item.Path == item.ExtendedProperty("System.AppUserModel.ID"):
            # Packaged apps are addressed by their registered AUMID, never
            # by a caller-provided shell namespace or shortcut arguments.
            package, separator, app = item.Path.partition("!")
            if separator and package and app and all(c.isalnum() or c in "._-!" for c in item.Path):
                yield label, "package", "shell:AppsFolder\\" + item.Path


if __name__ == "__main__":
    query = json.load(sys.stdin)
    print(json.dumps(list(installed(query))))
