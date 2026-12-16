"""Opt-in installed-app checks. Never attach to an existing Office document or browser profile."""

import os
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from freefall.elements import MAX_ELEMENTS
from freefall.window_session import identity, window_bounds
from test_window_session import native_controls

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or os.getenv("FREEFALL_WINDOWS_APPS") != "1",
    reason="requires built Freefall and opt-in installed Windows applications",
)


def read(send, hwnd, table="probe"):
    x, y, right, bottom = window_bounds(hwnd)
    return send("read", table=table, limit=MAX_ELEMENTS, bounds=[x, y, right - x, bottom - y])["elements"]


@contextmanager
def blank_office(product):
    import win32com.client

    from freefall._win32 import ensure_dpi_aware

    ensure_dpi_aware()
    app = win32com.client.DispatchEx(product + ".Application")
    docs = app.Documents if product == "Word" else app.Workbooks
    if docs.Count or app.Visible:
        pytest.skip("Could not isolate a blank application instance")
    doc = None
    try:
        doc = docs.Add()
        app.Visible = True
        hwnd = app.ActiveWindow.Hwnd if product == "Word" else app.Hwnd
        with native_controls(identity(hwnd)) as send:
            yield doc, hwnd, send
    finally:
        if doc is not None:
            doc.Close(False)
        if not docs.Count:
            app.Quit()


def test_word_document_anchor():
    with blank_office("Word") as (_, hwnd, send):
        rows = read(send, hwnd)
        document = next(row for row in rows if row["role"] == "AXTextArea")
        anchor = "probe:" + str(document["n"])
        assert anchor in send("track", keep=[anchor])["offsets"]


def test_excel_cell_round_trip_and_sheet_change():
    with blank_office("Excel") as (book, hwnd, send):
        sheet = book.Worksheets(1)
        cell = sheet.Cells(1, 1)
        assert cell.Value2 is None
        rows = read(send, hwnd)
        item = next(row for row in rows if row["title"] == cell.GetAddress(False, False) and "type" in row["actions"])
        anchor = "probe:" + str(item["n"])
        assert send("el_type", anchor=anchor, text="Freefall 中文 42").get("ok")
        assert cell.Value2 == "Freefall 中文 42"
        other = book.Worksheets.Add()
        assert send("el_type", anchor=anchor, text="stale").get("error")
        assert other.Cells(1, 1).Value2 is None
        assert cell.Value2 == "Freefall 中文 42"


@pytest.mark.parametrize("browser", ["chrome", "msedge"])
def test_browser_accessible_page(browser):
    import winreg

    import win32con
    import win32gui as gui

    from freefall._win32 import ensure_dpi_aware

    ensure_dpi_aware()
    with winreg.OpenKey(
        winreg.HKEY_LOCAL_MACHINE, rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{browser}.exe"
    ) as key:
        exe = winreg.QueryValue(key, None).strip('"')
    with TemporaryDirectory(prefix="freefall-browser-") as directory:
        title = "FF-" + uuid.uuid4().hex
        page = Path(directory) / "test.html"
        page.write_text(
            f'<!DOCTYPE html><meta charset=utf-8><title>{title}</title>'
            f'<input aria-label="ProbeField" oninput="document.title=\'{title}-\'+this.value">'
            f'<button onclick="document.title=\'{title}-Done\'">ApplyProbe</button>',
            encoding="utf-8",
        )
        proc = subprocess.Popen([
            exe, "--user-data-dir=" + str(page.parent / "profile"), "--no-first-run", "--disable-sync",
            "--no-default-browser-check", "--disable-background-networking", "--disable-background-mode",
            "--window-size=850,560", "--app=" + page.as_uri(),
        ])
        windows = []

        def find(h, _):
            if gui.IsWindowVisible(h) and gui.GetWindowText(h).startswith(title):
                windows.append(h)

        try:
            for _ in range(60):
                gui.EnumWindows(find, None)
                if windows:
                    break
                time.sleep(0.2)
            (hwnd,) = windows
            with native_controls(identity(hwnd)) as send:
                for attempt in range(4):
                    rows = read(send, hwnd)
                    if any(r["title"] == "ProbeField" for r in rows):
                        break
                    time.sleep(0.4)
                for label, operation, expected in [("ProbeField", "type", "abc123"), ("ApplyProbe", "press", "Done")]:
                    (item,) = [r for r in rows if r["title"] == label and operation in r["actions"]]
                    assert send("el_" + operation, anchor="probe:" + str(item["n"]), text="abc123").get("ok")
                    for _ in range(40):
                        if gui.GetWindowText(hwnd).startswith(title + "-" + expected):
                            break
                        time.sleep(0.05)
                    assert gui.GetWindowText(hwnd).startswith(title + "-" + expected)
        finally:
            for hwnd in windows:
                if gui.IsWindow(hwnd) and gui.GetWindowText(hwnd).startswith(title):
                    gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=4)
