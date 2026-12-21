"""User-directed local reply placement. No planner, capture, clipboard or keystrokes."""

from .commands import MAX_TYPE_CHARS
from .desktop_automation import Controls
from .window_session import BackgroundInput, WindowId, bind

EFFECTS = {
    "word": "替换 Word 正文选区，空选区在光标处插入",
    "cells": "按行列覆盖 Excel 所选区域，换行分行、制表符分列",
    "slide": "替换 PowerPoint 所选文本框全部文字",
    "caret": "在当前光标处插入",
    "range": "只替换当前选中的文字",
    "whole": "此控件无法核验选区，将替换输入框全部内容",
}


def candidates(elements):
    return {
        n: f"#{n} · {el.get('title') or el['role']} · ({el['x']}, {el['y']})"
        for n, el in elements.items()
        if el.get("enabled") is True and "type" in el.get("actions", ())
        and (el.get("edit") or el["role"] in {"AXTextField", "AXTextArea", "AXComboBox"})
    }


async def write_answer(ui, data):
    text = data["write_answer"]
    if not isinstance(text, str) or not text.strip() or "\0" in text or len(text) > MAX_TYPE_CHARS:
        raise ValueError(f"请提供非空纯文本，最多 {MAX_TYPE_CHARS} 字")
    from .desktop_center import enforce

    selected = WindowId.parse(data.get("window"))
    enforce(data, [selected], drive=True)
    target = bind(selected)
    if data.get("policy", {}).get("foreground"):
        from .config import Config
        from .safety import KillSwitch
        from .window_focus import WindowFocus

        ui.focus = WindowFocus(lambda: (target, None), KillSwitch(), Config().max_seconds)
    d = target.display
    controls = Controls(ui.automation, d)
    table = await controls.wait_for(1, d.width_pt, d.height_pt)
    options = candidates(table.elements) if table else {}
    if not options:
        raise ValueError("未发现可核验的可编辑控件。可以复制回答后手动粘贴。")
    choice = await ui.ask("选择写入位置。下一步将显示具体范围和内容。", choices=list(options.values()))
    if type(choice) is not int:
        ui.send(dict(type="cancelled"))
        return 1
    n = list(options)[choice]
    result = await place_text(ui, target, table, n, options[n], text)
    if result["ok"]:
        ui.send(dict(type="result", status="done", text="已写入并核验"))
        return 0
    if result.get("error"):
        ui.send(dict(type="error", text=result["error"]))
    else:
        ui.send(dict(type="cancelled"))
    return 1


async def place_text(ui, target, table, n, label, text, *, current=lambda: True, selection_only=False):
    """Bind confirmation to a single control, snapshot and literal value."""
    stale = dict(ok=False, error="控件或选区已变化，未写入")
    if not current():
        return stale
    el = table.get(n)
    anchor = f"{table.table}:{n}"
    effect = el.get("edit")
    native = None
    target.check()
    if "focus" in el["actions"]:
        ref = await ui.automation(op="el_focus", anchor=anchor)
        if not ref.get("hwnd") or not current():
            return stale
        native = BackgroundInput(target)
        snapshot = native.edit_snapshot(ref)
        effect = "caret" if snapshot[1][0] == snapshot[1][1] else "range"
    elif not effect:
        prepared = await ui.automation(op="prepare_write", anchor=anchor)
        effect = prepared.get("effect")
    if not current() or effect not in EFFECTS:
        return stale
    if selection_only and effect not in {"caret", "range", "word"}:
        return dict(ok=False, error="无法核验选区，已拒绝替换整个控件")
    prompt = f"{label}\n{EFFECTS[effect]}。不会按回车发送。\n\n{text}"
    if not await ui.ask(prompt, action=True):
        return dict(ok=False)
    focus = getattr(ui, "focus", None)
    if focus and not await focus.wait():
        return stale
    if not current():
        return stale
    target.check()
    if native:
        native.focus = focus
        updated = await ui.automation(op="el_focus", anchor=anchor)
        if not current() or updated != ref or native.edit_snapshot(updated) != snapshot:
            return stale
        native._edit(native.checked_root(), ref["hwnd"], (), text, expected_state=snapshot)
    else:
        result = await ui.automation(op="el_type" if el.get("edit") else "commit_write", anchor=anchor, text=text)
        if result.get("verified") is not True or result.get("ok") is not True:
            return dict(ok=False, error="目标已变化或写入未能核验，请检查原窗口，未重试")
    return dict(ok=True, verified=True)
