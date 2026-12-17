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
    result = send("read", table=table, limit=MAX_ELEMENTS, bounds=[x, y, right - x, bottom - y])
    assert "elements" in result, result
    return result["elements"]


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
            f'<button onclick="field.replaceWith(field.cloneNode(true));document.title=\'{title}-Done\'">ApplyProbe</button>'
            '<div role="document" aria-label="ArticleProbe" style="height:55px;overflow:auto">Visible article text</div>'
            '<input type="password" aria-label="SecretProbe" value="never-share">'
            '<div role="tablist" aria-label="ProbeList"><button role="tab" aria-selected="true">FirstProbe</button>'
            '<button role="tab" aria-selected="false" onclick="this.setAttribute(\'aria-selected\',\'true\')">NextProbe</button></div>'
            '<div role="textbox" contenteditable="true" aria-label="DraftProbe"></div>'
            f'<input id="selection" aria-label="SelectionProbe" value="AoldZ" oninput="document.title=\'{title}-\'+this.value">'
            '<script>const field = document.getElementById("selection");field.focus();field.setSelectionRange(1,4);</script>',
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
                assert "SecretProbe" not in str(rows) and "never-share" not in str(rows)
                article = next(r for r in rows if r["title"] == "Visible article text")
                assert article["readable"] and not article["actions"]
                assert "Visible article text" in send("read_text", anchor="probe:" + str(article["n"]))["text"]
                field = next(r for r in rows if r["title"] == "SelectionProbe")
                ref = "probe:" + str(field["n"])
                status = send("prepare_write", anchor=ref)
                assert status.get("effect") == "range", status
                assert send("commit_write", anchor=ref, text="改写").get("verified")
                for _ in range(40):
                    if gui.GetWindowText(hwnd).startswith(title + "-A改写Z"):
                        break
                    time.sleep(0.05)
                assert gui.GetWindowText(hwnd).startswith(title + "-A改写Z")
                assert send("commit_write", anchor=ref, text="不能重复").get("error") == "stale_target"
                tab = next(r for r in rows if r["title"] == "FirstProbe")
                assert tab.get("selected") is True
                draft = next(r for r in rows if r["title"] == "DraftProbe")
                assert draft.get("readable") and "type" in draft["actions"]
                key = "probe:" + str(draft["n"])
                assert send("el_type", anchor=key, text="临时草稿").get("verified")
                assert "临时草稿" in send("read_text", anchor=key)["text"]
                prepared = send("prepare_write", anchor=key)
                assert prepared.get("effect") in {"caret", "range", "whole"}, prepared
                assert send("el_type", anchor=key, text="已更改").get("verified")
                assert send("commit_write", anchor=key, text="不应写入").get("error") == "stale_target"
                assert "已更改" in send("read_text", anchor=key)["text"]
                from freefall.desktop_actions import relative_tab

                other = next(r for r in rows if r["title"] == "NextProbe")
                assert relative_tab({r["n"]: r for r in rows}, 1) == other["n"]
                assert other["selected"] is False and "press" in other["actions"]
                assert send("el_press", anchor="probe:" + str(other["n"])).get("ok")
                rows = read(send, hwnd)
                assert next(r for r in rows if r["title"] == "NextProbe")["selected"] is True
                for label, operation, expected in [("ProbeField", "type", "abc123"), ("ApplyProbe", "press", "Done")]:
                    (item,) = [r for r in rows if r["title"] == label and operation in r["actions"]]
                    assert send("el_" + operation, anchor="probe:" + str(item["n"]), text="abc123").get("ok")
                    for _ in range(40):
                        if gui.GetWindowText(hwnd).startswith(title + "-" + expected):
                            break
                        time.sleep(0.05)
                    assert gui.GetWindowText(hwnd).startswith(title + "-" + expected)
                # Recreating a DOM node invalidates action IDs. Drawing may reattach
                # to the unique replacement under the original parent.
                field = next(r for r in rows if r["title"] == "SelectionProbe")
                old = "probe:" + str(field["n"])
                assert send("validate", anchor=old).get("error") == "stale_target"
                assert old in send("track", keep=[old])["offsets"]
                assert send("el_type", anchor=old, text="must not run").get("error") == "stale_target"
        finally:
            for hwnd in windows:
                if gui.IsWindow(hwnd) and gui.GetWindowText(hwnd).startswith(title):
                    gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=4)


def selection(send, hwnd, kind, table="probe"):
    rows = read(send, hwnd, table)
    item = next((r for r in rows if r.get("edit") == kind), None)
    assert item is not None, {r["role"] for r in rows}
    return table + ":" + str(item["n"])


def test_word_selection_edit_and_change():
    with blank_office("Word") as (doc, hwnd, send):
        doc.Content.Text = "before: replace after"
        doc.Range(8, 15).Select()
        key = selection(send, hwnd, "word")
        doc.Range(0, 1).Select()
        assert send("el_type", anchor=key, text="wrong").get("error")
        doc.Range(8, 15).Select()
        key = selection(send, hwnd, "word", "fresh")
        assert send("el_type", anchor=key, text="核对").get("verified")
        assert doc.Content.Text.strip() == "before: 核对 after"
        doc.Range(0, 0).Select()
        key = selection(send, hwnd, "word", "insert")
        assert send("el_type", anchor=key, text="前缀").get("verified")
        assert doc.Content.Text.strip() == "前缀before: 核对 after"


def test_excel_selected_rectangle_round_trip():
    with blank_office("Excel") as (book, hwnd, send):
        sheet = book.Worksheets(1)
        sheet.Range("B2:C3").Select()
        key = selection(send, hwnd, "cells")
        assert send("el_type", anchor=key, text="too short").get("error")
        assert sheet.Range("B2").Value2 is None
        result = send("el_type", anchor=key, text="甲\t乙\n=1+1\t0042")
        assert result.get("verified"), result
        assert sheet.Range("B2:C3").Value2 == (("甲", "乙"), ("=1+1", "0042"))
        assert not sheet.Range("B3").HasFormula
        key = selection(send, hwnd, "cells", "changed")
        sheet.Range("B2").Value2 = "changed"
        assert send("el_type", anchor=key, text="1\t2\n3\t4").get("error")
        assert sheet.Range("B2").Value2 == "changed"
        sheet.Range("C2").Formula = "=1+2"
        assert not any(r.get("edit") == "cells" for r in read(send, hwnd, "formula"))
        assert sheet.Range("C2").HasFormula
        sheet.Range("B2:Z300").Select()
        assert not any(r.get("edit") == "cells" for r in read(send, hwnd, "large"))


def test_powerpoint_selected_shape_and_slide_change():
    import win32com.client

    from freefall._win32 import ensure_dpi_aware

    ensure_dpi_aware()
    import win32gui as gui

    def frames():
        result = set()

        def visit(hwnd, _):
            if gui.IsWindowVisible(hwnd) and gui.GetClassName(hwnd) == "PPTFrameClass":
                result.add(hwnd)

        gui.EnumWindows(visit, None)
        return result

    app = win32com.client.DispatchEx("PowerPoint.Application")
    if app.Presentations.Count:
        pytest.skip("Do not attach to existing presentations")
    app.Visible = True
    doc = app.Presentations.Add()
    try:
        slide = doc.Slides.Add(1, 12)  # ppLayoutBlank
        other = doc.Slides.Add(2, 12)
        shape = slide.Shapes.AddTextbox(1, 40, 40, 300, 90)
        shape.TextFrame.TextRange.Text = "before"
        window = doc.Windows(1)
        assert app.Presentations.Count == 1 and doc.Windows.Count == 1
        hwnd, = frames()
        window.View.GotoSlide(1)
        shape.Select()
        with native_controls(identity(hwnd)) as send:
            key = selection(send, hwnd, "slide")
            assert send("el_type", anchor=key, text="标题").get("verified")
            assert shape.TextFrame.TextRange.Text == "标题"
            shape.Select()
            key = selection(send, hwnd, "slide", "again")
            window.View.GotoSlide(2)
            assert send("el_type", anchor=key, text="stale").get("error")
            assert not other.Shapes.Count
            window.View.GotoSlide(1)
            line = slide.Shapes.AddLine(10, 10, 90, 10)
            group = slide.Shapes.Range((shape.Name, line.Name)).Group()
            group.Select()
            key = selection(send, hwnd, "slide", "group")
            assert send("el_type", anchor=key, text="组合").get("verified")
            assert group.GroupItems.Item(1).TextFrame.TextRange.Text == "组合"
    finally:
        doc.Saved = True
        doc.Close()


@pytest.mark.skipif(not os.getenv("FREEFALL_FEISHU_HWND"), reason="Requires an explicitly chosen Feishu window")
def test_feishu_read_only_discovery_and_tracking():
    from freefall._win32 import ensure_dpi_aware
    from freefall.desktop_library import application

    ensure_dpi_aware()
    hwnd = int(os.environ["FREEFALL_FEISHU_HWND"])
    window = identity(hwnd)
    if Path(application(window)).stem.casefold() not in {"feishu", "lark"}:
        pytest.fail("Expected a Feishu window")
    with native_controls(window) as send:
        rows = read(send, hwnd)
        counts = {role: sum(r["role"] == role for r in rows) for role in {"AXTab", "AXButton", "AXTextArea"}}
        print("Feishu UIA", counts)
        # Content varies with the active page. Only check live actionable
        # references. Never invoke, read text or log names on a real account.
        keep = [f"probe:{r['n']}" for r in rows if r["actions"]][:5]
        if not keep or not send("track", keep=keep).get("offsets"):
            pytest.fail("No trackable Feishu controls exposed")


def test_excel_merge_requires_exact_selection_and_value():
    with blank_office("Excel") as (book, hwnd, send):
        sheet = book.Worksheets(1)
        merged = sheet.Range("B2:C3")
        merged.Merge()
        merged.Select()
        key = selection(send, hwnd, "cells")
        assert send("el_type", anchor=key, text="=1+1").get("verified")
        assert sheet.Range("B2").Value2 == "=1+1" and not sheet.Range("B2").HasFormula
        key = selection(send, hwnd, "cells", "again")
        merged.UnMerge()
        assert send("el_type", anchor=key, text="stale").get("error")
        assert sheet.Range("B2").Value2 == "=1+1"
