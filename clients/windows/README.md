# Freefall for Windows

## Desktop preview

The Chinese-language desktop app uses WPF and the existing Windows Python
capture, planner, safety gate and input backends. It starts a worker per
request over private pipes. No separate server or Rust compiler is needed
for this source build. Use Windows x64 with .NET Framework 4.8, CPython
3.11+ and uv. From the repository root in PowerShell, skip the first two
commands if the project environment is already installed.

```powershell
uv venv --python ">=3.11" .venv
uv pip install --python .venv/Scripts/python.exe -e '.[dev]'
& ./clients/windows/desktop/build.ps1
& ./build/Freefall.exe
```

Keep the executable under `build` alongside the project's `.venv` directory
at the repository root. The MSI build stages the same app under `bin` and
provides its own Python runtime.

- Use **Ctrl+Alt+Space** or the tray icon to open the panel. The minus button
  hides it. The close button quits. Hold **Ctrl+Alt+V** to dictate and release
  to stop. The microphone button also toggles dictation. Both use the local
  Windows desktop speech recognizer, with a 45-second limit. By default
  review the text before submitting. **松开发送** opts into sending the
  task and screenshot on shortcut release. It applies to an unchanged
  transcript started with an empty field and a real model. Manual dictation,
  errors and timeouts never auto-submit. Control still requires approval.
  Enable **本地朗读回复** to hear model replies using a
  Windows voice. Starting dictation cancels speech.
- The default **fake:demo** uses real screenshots and a scripted plan offline.
  It ignores the prompt. For your own task expand **模型和密钥**, choose or
  enter a `vendor:model` and supply a one-task API key or use the usual
  environment variable. The key field clears on submission and model changes.
  **保存密钥** explicitly saves the key in Windows Credential Manager. Select
  **使用此模型的 Windows 凭据** to use it again. Credentials are bound to the
  model and endpoint. **删除** forgets that binding. A typed key takes
  precedence over a saved one. The app never displays saved key values.
- **预演** previews planned actions. **指导** only explains and marks up
  the screen with points, circles, arrows and highlights. **控制** requests
  permission each run. Because this frontend has no element table, every
  action scored by the risk gate requires confirmation. Press **Y** while the
  prompt has focus to approve. For a pointer command the companion marks
  its target before confirmation. Moving the mouse can interrupt the action.
  Prompts expire after 60 seconds. The mode resets to preview after a run.
- **后台** requires one selected window. The agent can click standard Win32
  push buttons and checkboxes, scroll, or click a plain Edit control and
  then type. Authorization prompts can take focus. The input backend itself
  uses targeted control messages, never global input. Password and read-only
  edits, drags, modifier shortcuts and custom controls are unsupported.
  Applications can ignore posted messages. Check the resulting screen.
- **Esc twice** stops a running task. The tray menu also has a stop command.
  Input hooks may miss keys while an elevated application has focus.
- **只共享一个窗口** limits preview, guide or background to the selected
  top-level window. Separate dialogs are outside that scope. Keep the window
  visible, in place and at the same size. A change of owner, movement,
  minimization, a blank frame or a capture timeout stops sharing without
  falling back to screen capture. Hardware-accelerated apps may return
  incomplete frames. Use preview to check compatibility. The dedicated
  capture process handles one frame at a time with a two-second response
  timeout and a 5120 × 2880 pixel budget. Global control requires full
  display capture. With window sharing off the configured display is used
  (by default the display under the pointer at startup). Real models receive
  screenshots and task text, including in preview. Only the ten most recent non-demo
  requests are kept for reuse until exit. Explicitly enabling session logs
  writes additional local events under the configured data directory.

For a Windows smoke test, run `build\Freefall.exe --smoke` with the app
closed. It captures the real display offline, checks the scripted task and
pointer events, opens both overlay windows, exercises the drawing primitives
and exits. It never requests microphone access or injects input. Exit code
zero indicates success. The Python tests in `tests/test_desktop.py` exercise
the gate, mapping, cancellation and worker lifetime with simulated inputs.

To test private capture and background delivery on an interactive Windows
desktop, run the following in PowerShell. The tests own their windows and
use an offline planner. The credential tests use a simulated vault.

```powershell
& ./clients/windows/desktop/test-voice.ps1
$env:FREEFALL_WINDOWS_E2E = "1"
.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider tests/test_desktop.py tests/test_desktop_keys.py tests/test_window_session.py
```

## Rust command-line client

The Windows client: the shared Rust core (`../core`) plus real Windows
backends. One binary, `freefall-windows`, talks to the brain over the loopback
WebSocket like the macOS app does.

```
freefall-windows [--brain ws://127.0.0.1:8765/v1/session] [--text "..."]
                 [--mode dry-run|background|guide] [--private APP] [--seconds N]
freefall-windows --fake ...      # fake backends, any OS: nothing captured or touched
```

Dry-run is the default. Full screen is the default capture scope; `--private
APP` (the executable name, e.g. `notepad`) binds the session to the topmost
running instance of that app (pid plus process creation time). The client
prints what it shares before the first frame, and Windows draws its yellow
capture border around it while the run lasts. Esc twice stops everything.

Command results and replies go to stdout. The exit status is 0 when the task
is done, when you stopped it with Esc twice, or when there was no `--text`
(a connection check); 1 when the brain stopped the task, `--seconds` ran out
first or the run failed (no brain, for one), with the reason on stderr; 2 for bad arguments, including a blank
`--text`. The Linux client (`freefall-linux`) shares this runner.

If every build script fails on Windows with `LNK1104: cannot open file
...build_script_build-*.exe`, the checkout path is too long: files under
`clients\target` add about 130 characters, and the linker cannot open paths
over 260. Clone to a shorter path, or point Cargo at a short folder for the
session:

```powershell
$env:CARGO_TARGET_DIR = "C:\ft"
```

## What each part does

| Part | Windows API | Decisions (tested on any OS) |
|---|---|---|
| Process identity, window list | `OpenProcess` + `GetProcessTimes` (exited processes refused), `EnumWindows`, `IsWindowVisible`, `IsIconic`, `DWMWA_CLOAKED`, `DWMWA_EXTENDED_FRAME_BOUNDS` | `winlist.rs` |
| Capture, full screen | Windows.Graphics.Capture monitor item, D3D11 staging readback, WIC JPEG | `frame.rs` (crop, downscale to 1920 wide) |
| Capture, Private mode | one capture item per top-level window of the target, composited on black; no window or a failed window capture means no frame; `Frame.owner` is the target | `frame.rs` (composite), `winlist.rs` (paint order) |
| Accessibility | `IUIAutomation`, `ElementFromHandleBuildCache` on the target's windows, one cache request (control view, subtree) | `uia.rs` (`to_ax`, rect mapping, re-locating an element) |
| Secure fields | `IsPassword` cached; the value is never in the cache request and is read afterwards for plain fields only, never for a password field or under one; a password field is never acted on by element | `uia.rs` (`reads_value`, `plan_act`) |
| Act, background | `InvokePattern`, `TogglePattern`, `SelectionItemPattern`, `ExpandCollapsePattern`, `ValuePattern.SetValue`, `SetFocus`; raw lines as messages posted to the target's own windows (`WindowFromPoint` checked against the target; keys go to the target thread's focus window, or, when Windows reports none because the app is in the background, its caret window, active window, then topmost window). The pointer never moves. Shortcuts with modifiers need drive mode. | `uia.rs` (`plan_act`), `background.rs`, `winlist.rs` (`first_window`) |
| Act, drive | `SendInput`, every record tagged `EVENT_TAG` in `dwExtraInfo`; refused while the user holds left or right Shift, Ctrl, Alt or Win (keys the agent holds itself are left out); in Private mode every point and press must be on the target's window and keys go out only while it is in front; punctuation through `VkKeyScanExW` on the foreground layout | `keys.rs` (`drive`, `modifier_guard`, `require_on_target`) |
| Held keys and buttons | what the agent holds (`hold control`, `hold mouse`) is tracked and let go of on Esc twice, takeover, `release all`, a `SendInput` that Windows cuts short (including a character left half typed) and exit; `computer.input.nack` lists what was released | core `plan::Held`, `Input::release_all`; `keys.rs` |
| Esc twice, takeover | `WH_KEYBOARD_LL` and `WH_MOUSE_LL` on their own thread, never swallowing input; the session polls them between brain messages and before every command; if the hook loop fails (`GetMessageW` returns -1) the session stops as if Esc was pressed twice | `hooks.rs`, core `safety.rs`, `session.rs` (`poll_user`) |

Esc twice stops the session in every mode. Takeover (user input interrupting
the agent) applies while commands run or the agent holds a key or button,
and not in background or guide mode, as in the macOS app: the rest of the
batch never runs and held keys are let go.

Esc twice may not reach Freefall while a window running as administrator
has focus: Windows does not pass input meant for an elevated window to a
non-elevated process's hooks. Click a normal window first, or close the
terminal running `freefall-windows`. The client says so before the first frame.

Drive mode needs a consent UI the headless binary does not have, so
`freefall-windows` refuses `--mode drive` today (TODO in
`clients/core/src/runner.rs`). The drive fixes above are tested with fakes on
any OS and, on the Windows runner, by `tests/e2e_windows.rs`; none has run on
a real desktop yet.

The session sends `platform: "windows"` in `session.create`, so the brain plans
ctrl shortcuts (`cmd` is the Windows key there), the safety gate confirms
Shift+Delete and checks other combos for risk, and typed text goes through
the Windows shell deny rules.

Coordinates: the client is per-monitor DPI aware (v2), so global points are
physical pixels and every display reports scale 1. Full-screen capture uses
the primary monitor (display 1). At startup, `--private APP` picks the monitor
showing the largest part of the app's topmost visible window. It stays on
that monitor for the session. If you move the app to another monitor, start
a new session there.

## Tests

```
make test-windows      # every decision above, on any OS
make check-windows     # the real backends type-check for x86_64-pc-windows-msvc, warnings denied
make test-clients      # plus the real brain: tests/brain_platform.rs checks ctrl is planned for this client
```

`tests/e2e_windows.rs` runs on a real Windows desktop only (the
`windows-latest` CI job sets `FREEFALL_WINDOWS_E2E=1`): it starts the brain
with a scripted fake model and the fixture app (`src/bin/fixture.rs`: a Name
field, a Password field holding a known secret, a button), binds to the
fixture in Private mode, types into the field and presses the button through
UI Automation, and checks that the fixture saw the press, the secret never
appeared in any tree, every read and frame was the fixture's, a full-screen
frame is a JPEG of the primary display, and the hooks turn the user's Esc
twice into a stop while ignoring the agent's own tagged Esc.

## What has never run on real Windows

Everything under `src/win/`, the fixture app and `tests/e2e_windows.rs` have
only been type-checked (`make check-windows`); there was no Windows machine
and the `windows-latest` CI job is waiting on GitHub Actions billing. The
first run there is the real test of: capture (monitor and per-window, the
first-frame wait, resize handling), the WIC JPEG settings, the UIA cache
request and pattern calls, posted background messages, SendInput, the hooks,
the fixture's element numbering, and the MSI. The OS-neutral modules listed
above are fully tested on macOS.

## Packaging

`packaging/build-msi.ps1` builds `Freefall-<version>-x64.msi` (WiX 5, pinned):
the release client in `bin\` (added to PATH), the python.org Windows
embeddable Python in `brain\python\` (version and SHA-256 pinned in the
script), the brain and its dependencies next to it, and `freefall-brain.cmd`
to start it on loopback.

- **Signed Python.** Windows Smart App Control, which runs only signed or
  reputable code, blocked the unsigned `_asyncio.pyd` and `_overlapped.pyd` of
  the earlier standalone CPython, so the brain could not start (public #810).
  python.org's embeddable Python is signed, and the build fails unless every
  `.exe`, `.dll` and `.pyd` in it has a valid signature from an exact,
  expected signer, matched by certificate thumbprint and common name: the
  Python Software Foundation for everything except `vcruntime140.dll` and
  `vcruntime140_1.dll`, which are Microsoft's: their own signature ("Microsoft
  Windows Software Compatibility Publisher"), or the Windows system catalog's
  ("Microsoft Windows"), which Windows can report instead because it ships the
  same DLLs. The SHA-256 pin on the archive fixes the files themselves. A
  failed check lists every file that did not match.
- **Hash-locked dependencies,** as the macOS DMG does: every dependency is an
  exact pin in `pyproject.toml` (with `pywin32`, mcp's Windows-only
  dependency, under a `sys_platform == 'win32'` marker), installed from
  `scripts/brain-lock-windows.txt` (`python3 scripts/dmg_brain.py lock`
  regenerates it with `uv pip compile --python-platform x86_64-pc-windows-msvc
  --generate-hashes`) with `--require-hashes --no-deps`, wheels only, from
  PyPI only, with `PIP_CONFIG_FILE` set to the null device and no `PIP_*`
  variable from the build machine. The build fails if the lock and the pins
  differ or if pip installed anything that is not an exact pin. The embeddable
  Python has no pip, so a host Python of the same minor version installs into
  its `Lib\site-packages` through a throwaway build venv, and the brain itself
  is built offline (`--no-build-isolation --no-index`) with the locked
  setuptools.
- **Still unsigned:** the client and the compiled parts of some dependency
  wheels (cffi, cryptography, msgpack, pillow, pydantic-core, pywin32,
  rpds-py, websockets). The build prints them; Smart App Control judges those
  by reputation.
- **Isolated brain:** `freefall-brain.cmd` runs `python.exe -I -B`, so user
  site-packages, `PYTHONPATH` and `PYTHONUSERBASE` cannot load code into it.
- **No build-machine paths:** the client is built with `--remap-path-prefix`
  for the checkout and the cargo home, pip installs with `--no-compile`,
  `direct_url.json` and the console-script launchers are removed, byte-code is
  compiled once with
  `python -B -m compileall -f -s <stage> -p brain\python --invalidation-mode unchecked-hash`,
  and the build fails if any staged file still names the checkout, the stage
  folder or the cargo home.

It builds a file; it does not sign, upload or publish. The `msi` CI job runs it
on every pull request, with Python 3.13 as the host.

```
pwsh clients/windows/packaging/build-msi.ps1 -HostPython python
```
