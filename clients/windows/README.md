# Freefall for Windows

## Connections and permissions

In **设置 → 模型**, check local CLI status or choose the existing Codex
ChatGPT login. Claude and Antigravity only report status. Configure their
respective API providers separately. Save named planner profiles and apply
to switch for this session. Startup still uses the project `.env`. A custom
URL requires `openai-compatible:model` and a separate temporary or Windows
credential. Profiles never contain keys. Deleting one leaves its credential
in Windows Credential Manager.

**设置 → Brain** defaults to the private worker. To test a separate server,
run `.venv/Scripts/freefall.exe serve --provider fake:demo` and enter
`ws://127.0.0.1:8765/v1/session`. Use a trusted WSS endpoint outside
loopback. Preview, guidance, desktop control, background UI Automation
and Live can use this connection. The demo server only tests the protocol.
For Live, choose a realtime model and configure its credentials and voice
policy on the server. The client asks before sharing text, frames, control
information or microphone audio. It never forwards local planner keys.
Each input needs local approval and an unchanged target. Remote sessions
do not support multi-window delegation, expanded permissions, local
dictation or the auxiliary vision planner. Clear the URL to return to the
built-in worker. The connection log keeps the latest 100 events in memory.

**设置 → 隐私** controls desktop input, local speech and sharing scope.
Select a display or the screen under the pointer. Use **预览共享范围**
to check a local snapshot before starting. In a multi-window workspace
this snapshot shows the primary window only. With a window selected, **合成同进程窗口** combines
up to four visible windows of the same process, including new dialogs
and other documents. Gaps stay black. This is a read-only view for preview
and guidance, including Live guidance. Separate processes are excluded.

Excluded executables disable remembering the original selection and
normally require a single window. For read-only tasks you can opt into
**遮蔽排除应用后共享屏幕** unless window sharing is mandatory. Masking covers
top-level window rectangles and cannot protect embedded content, taskbar
thumbnails, notifications or transient changes. For sensitive material,
share one allowed window. Assistant and annotation capture settings are
independent. Stop sharing from the red indicator or double Escape.

## Desktop preview

The Chinese-language desktop app uses WPF and the existing Windows Python
capture, planner, safety gate and input backends. The desktop app keeps a local Python process
on a private pipe. Each request creates a fresh Brain session with its own
task store, capture buffer, credentials and consent. The process reloads
the project environment for each request and exits when the pipe closes.
No separate server or Rust compiler is needed for this source build. Use Windows x64 with .NET Framework 4.8, CPython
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

The Windows desktop launcher reads `.env` from the repository root (or the
installation root) at startup and for each task. Set `FREEFALL_PROVIDER`
to a `vendor:model` to select it on startup. Restart after changing the
default model. Nonempty provider keys and base URLs override the inherited
environment for that worker. The panel can override the model or key for
a task. Other settings, including safety controls, are ignored in this file.
Without a configured default the app starts in offline demo mode. Keep
`.env` private and outside Git.

- Use **Ctrl+Alt+Space** or the tray icon to open the panel. The minus button
  hides it. The close button quits. Hold **Ctrl+Alt+V** to dictate and release
  to stop. The microphone button also toggles dictation. Both use the selected local
  recognizer with a 45-second limit. Windows interim speech
  appears below the volume meter. Only recognized phrases enter the editor.
  Review the text before submitting or enable **松开发送** to send the
  task and screenshot on shortcut release. It applies to an unchanged
  transcript started with an empty field and a real model. Manual dictation,
  errors, incomplete speech and timeouts never auto-submit. Control still requires approval.
  Enable **朗读回复** to hear model replies using a
  Windows voice. Starting dictation cancels speech.
- The default **fake:demo** uses real screenshots and a scripted plan offline.
  It ignores the prompt. For your own task expand **模型和密钥**, choose or
  enter a `vendor:model` and supply a one-task API key or use the usual
  environment variable. The key field clears on submission and model changes.
  **保存密钥** explicitly saves the key in Windows Credential Manager. Select
  **使用此模型的 Windows 凭据** to use it again. Credentials are bound to the
  model and endpoint. **删除** forgets that binding. A typed key takes
  precedence over a saved one. The app never displays saved key values.
- **预演** previews planned actions. **指导** explains and marks up the screen
  without operating the computer. It stays selected for the next question.
  The pointer and [screen drawing commands](../../src/freefall/draw.py) support
  coordinates, numbered steps, shapes, ink, labels and answer cards. Headings,
  bullets and code blocks have basic formatting. Read longer answers in the
  panel. The overlay accepts no clicks. Marks fade after six seconds unless
  kept. A named mark can be replaced or erased, and a rectangular erase
  removes intersecting marks. Use **清除屏幕标注**, the tray menu or **Esc**
  in the idle panel to clear marks. Starting another task also clears them.
  In single-window mode, numbered element marks follow the control as it
  moves. A coordinate mark can also attach to the unique smallest control
  under its center. Freehand ink stays in place. Hiding a control, changing
  its identity or losing the window drops the associated mark. SF Symbols
  are unavailable.
- **连续追问** is opt-in. Expand **本次追问摘要** to review the previous
  questions and replies. The app holds up to six summaries in memory for
  30 minutes each. It checks the model, service URL, mode, display geometry
  and shared window identity before passing them to the planner. Turning
  the option off clears the summaries. **新对话** also clears the current
  draft, recent requests and marks. An answer never grants control permission.
- **控制** requests permission each run. Every action scored by the risk
  gate requires confirmation. Press **Y** while the
  prompt has focus to approve. For a pointer command the companion marks
  its target before confirmation. Moving the mouse can interrupt the action.
  Prompts expire after 60 seconds. Both control modes reset to preview after a run.
- **后台** requires one selected window. UI Automation supports Invoke,
  Toggle, SelectionItem, ExpandCollapse and Value on compatible controls.
  `type #N` replaces a writable edit's entire value. On compatible native
  Edit and RichEdit fields, `focus #N` targets a field without bringing
  the window forward. Plain `type "text"` then replaces the selection or
  inserts at the caret. The client checks the resulting text locally.
  Ctrl+A, Ctrl+Home/End, Ctrl+Left/Right, their Shift extensions and
  Shift+Left/Right use selection messages. Double-click and drag selection
  are limited to plain Edit fields. Right-click requests a context menu.
  Global shortcuts and cross-window drags are unavailable. Authorization
  prompts and apps can take focus.
- **跟随应用窗口和弹窗（同一进程）** is an optional permission for one
  background task or Live window session. It follows foreground windows
  in the original process and enabled modal popups of disabled owners.
  Other documents in that process may become visible to the model.
  One window is captured at a time. Switching invalidates existing control
  references. Keep the starting window open and unminimized. Popups hosted
  in another process need separate sharing. For manually chosen windows
  use Live workspace mode instead. The two permissions are exclusive.
  Automatic tab approval is unavailable with application sharing.
- **Esc twice** stops a running task. The tray menu also has a stop command.
  Input hooks may miss keys while an elevated application has focus.
- **Switching windows** in the WPF client pauses delivery of single-window
  commands and hides the pointer and ink. Switch back to the same window to
  continue. Pending input still has to pass the usual identity, geometry,
  permission and control checks. An action already sent to Windows cannot be
  recalled. A lost target or an expired task can require a new request.
  Capture, model calls and confirmation deadlines can continue during a pause.
  The stop button remains available. This follows the current target in Live
  workspaces and application-following mode. Whole-display sharing and
  read-only composite views do not have a single foreground target.
- **只共享一个窗口** starts with one selected top-level window. Leave
  **合成同进程窗口** and application following off to keep that boundary.
  Capture follows moves and resizes of the same window.
  A change in geometry invalidates old control references. Wait for a stable
  frame and find the control again. A change of owner, minimization, a blank
  frame or a capture timeout stops sharing without falling back to screen capture. Hardware-accelerated apps may return
  incomplete frames. Use preview to check compatibility. The dedicated
  capture process handles one frame at a time with a two-second response
  timeout and a 5120 × 2880 pixel budget. Global control requires full
  display capture. With window sharing off the configured display is used
  (by default the display under the pointer at startup). Real models receive
  screenshots and task text, including in preview. The quick picker holds the
  ten latest non-demo requests until exit.

### Local commands and execution checks

Choose **仅本地指令** in preview, control or background mode to run without
a provider or key. Pick an example, edit the arguments and start. The picker
inserts commands using the shared instant syntax. Preview simulates actions.
An unrecognized local-only request stops on the device. With a real planner
selected and this option off, recognized commands still run locally and
other requests go to the planner. Local commands skip automatic long-term
memory. The optional local task archive can still record the request text.

- Try `scroll down`, `page up` or `again`. A repeat uses the last successful
  scroll for up to 15 seconds in the same capture scope and execution mode.
- Try `next tab` or `previous tab`. Background mode needs one switchable
  tab group with one selected tab. Direct typing and supported edit keys
  such as `press ctrl+a` prefer the focused native editor. With no visible
  focus, only a unique writable native editor qualifies. An incomplete
  control list or ambiguous target stops the command.
- In full-display mode try `open 飞书`, `open Downloads` or
  `open https://example.org`. Review the resolved target before approving.
  App names use Windows registrations and installed display names.
  Single-window tasks cannot open external targets.
- `copy 0 0 320 180` copies the top-left rectangle of the current capture
  after confirmation. The arguments are left, top, width and height in
  screenshot pixels, which can differ from desktop pixels. This replaces
  the clipboard. Preview leaves the clipboard alone.

### Windows desktop updates (from 0.2.7)

Use **设置 → 通用 → 检查更新** or the tray menu. The startup check is enabled
by default and runs at most once per 24 hours. Turn it off in the same tab.
Checks contact the public GitHub Releases API for `sskdy/freefall` without
project credentials. A manual check can run at any time while idle.

Save your work and settings before clicking **立即更新**. Freefall verifies the
signed manifest and installer, exits, runs the per-user MSI, then reopens.
The updater does not write user preferences, history or `.env`. Users of 0.2.6
and earlier need to install a version with this feature manually first.

#### Publishing an update

1. Set `Updates.Version` in `desktop/Updates.cs` and use that version for the
   WPF MSI built with `packaging/WindowsDesktop.wxs`. Include the Python package
   data, in particular `windows_update_keys.json`.
2. On the signing account run the following from the repository root after
   finalizing the MSI. Substitute the release version.

   ```powershell
   $version = "0.2.7"
   .venv/Scripts/python.exe -B scripts/sign-windows-update.py --version $version --msi "build/Freefall-Windows-$version-x64.msi"
   ```

3. In a draft release tagged `windows-vX.Y.Z`, upload the MSI,
   `freefall-update.json`, `freefall-update.json.sig` and `SHA256SUMS.txt` together.
   Check the uploaded digests before publishing. Release text is displayed as
   plain text. Installation uses only the signed installer metadata.

The Ed25519 private key is protected with Windows DPAPI for the signing account
at `%LOCALAPPDATA%\FreefallRelease\windows-ed25519.dpapi`. Keep it outside the
repository and installer. Preserve the signing profile and its recovery material.
Do not run `--init` for subsequent releases. Losing the signing identity requires
a manual upgrade unless a replacement public key was shipped in advance.

### Authorization and verification

Choose **设置 → 隐私 → 任务执行模式**. The preference persists across restarts.
New Windows profiles default to **自主**. Upgrades keep saved modes. Older profiles
with setup or desktop preferences but no saved mode retain **谨慎**.
For desktop control and single-window background tasks,
**谨慎** asks before each input, **智能** allows verified navigation and search, and **自主**
starts with the user's task submission and skips risk scoring and per-step confirmation.
This includes sending and deleting. Hard blocks and window boundaries still apply. Press Esc twice to stop.

For **Live · 单窗口操作** or **Live · 跨窗口协作**, the saved choice selects the
default navigation policy below. You can change it for the current session.

| Policy | Operations allowed after initial approval |
| --- | --- |
| 谨慎 | Confirm each input and scroll |
| 智能 | Scroll and select low-risk tabs |
| 任务授权 | Also select low-risk list rows and expand or collapse tree nodes |

For navigation, the target must have a name, an enabled UIA pattern and
a matching role, outside menus and dialogs. A missing or failed risk
decision requires confirmation. Text input, clipboard writes, opening
targets, toggles and button presses always require approval. Whole-desktop control and application sharing
have separate policies. In Live, **视觉辅助** with **智能** or **任务授权**
adds a second visual risk check for eligible controls. It sends the active
window and action context to the planner and can incur additional charges.
Failed checks return to manual approval.

**智能** uses extra calls with screenshots and task context in
non-Live control and background tasks. Enter an image-capable
`vendor:model` or set `FREEFALL_DECISION_PROVIDER` in the project `.env`.
A blank field uses the planner. A different verifier uses its own provider
configuration, independent of any temporary or saved planner key. These
calls may incur charges. Instant commands stay local. A missing completion
verdict leaves the result unverified.

If the target becomes stale before dispatch, the background planner drops
the batch and can replan from a fresh observation up to twice. An uncertain
write stops execution. Verification never resends the write.

### Reply actions

**最近回答** shows the last assistant response. **复制回答** copies it as
plain text. **继续润色** prepares an editable Guide prompt. Review the
draft and screen scope before submitting.

For **插入或改写选区**, choose a window and an editable control. Review
the proposed scope and text. The local write path accepts up to 2,000
characters, with no planner, screenshot, Enter key or history entry.
Windows edit controls insert at the caret or replace the selection.
For browser and Feishu controls, support depends on the exposed UIA
patterns. When only a writable value is available, the confirmation
explicitly describes whole-field replacement. A changed selection or
value stops the write. Check the destination manually if verification fails.

Word uses the main document selection. Excel uses the selected rectangle,
with tabs between columns and newlines between rows. PowerPoint replaces
all text in the selected text box. Copy the reply manually if the target
does not expose a compatible editor.

### First launch and diagnostics

The six-step **启动引导与诊断** window runs on first launch. Closing it
preserves the current step under the current user's Freefall registry key.
Complete or skip the tour to dismiss it on future launches. Reopen it
from the tray or **设置 → 通用**. The local check enumerates displays and
audio inputs, checks planner configuration, briefly installs and releases
input hooks, and probes the wizard itself through UI Automation. The
separate permission tests capture and release one frame in memory or
open and close the default microphone without starting a recording. Only
the explicit planner connection test contacts a model. The final step
can run an offline preview when the panel has no draft, manual key or
private target.

### Desktop settings and returning to an editor

Open **设置** in the panel or tray. **通用** controls login startup, starting
in the tray, the panel theme, the default sharing scope and mouse takeover
tolerance. The default is zero. The slider affects movement in physical
pixels only. Mouse buttons, scrolling, keys and the double-Esc stop still
work. Use the storage button to manage memory and task history.

**快捷键** records the panel (Ctrl+Alt+Space), hold-to-talk (Ctrl+Alt+V)
and stop (Ctrl+Alt+S) shortcuts. Save to apply. Conflicting assignments
leave your existing bindings in place. Desktop preferences live in the
current user's registry under `Software\Freefall\Desktop`. The model tab
sets the planner, verifier and Live choices for this session. Testing the
planner sends a short fixed prompt with project credentials and may incur
charges. It sends no screenshots, task content or microphone audio.

**助手** controls visibility, pointer following while idle, movement speed,
drawing and capture exclusion. **记住原输入框和选区** is opt-in. Put
the caret in a supported edit control or select text and summon the panel
with its shortcut. The local helper keeps one snapshot for up to five
minutes. **填入草稿** prepares a polish, translation or summary request for
review. Check the sharing scope before sending it. **写回输入** and
**写回答案** preview the exact text for confirmation and check the original
window, control and range again. This path supports standard edit controls,
compatible UI Automation fields and Word main document selections. Password
fields and ambiguous selections are skipped. If verification fails, check
the original window before trying again.

### Voice preferences

In **设置 → 本地模型**, pick a model and use **下载 / 修复**, then
**启用听写**. The Windows MSI dependency lock includes the CPU inference
runtime. For a source install on Windows x64 with Python 3.11–3.13 include
the optional `local-stt` extra alongside `dev` in the setup command.
Whisper Small and Turbo support multilingual dictation. The same pinned
model catalog and SHA-256 checks are used on macOS. Downloads come from
Hugging Face into `%USERPROFILE%\.freefall\models` by default.
Cancellation waits for the current network read. Verified files are
reused on retry. **校验** checks all model files. **移除** removes the
catalog files for one model. **切回 Windows 听写** switches back explicitly.
Offline dictation transcribes locally, including in Live guidance without
a realtime model. Submitting a task can still share text and screenshots.


Expand **语音设置** to choose the microphone for dictation and Live.
Refresh after connecting a device. If a selected device's index or name
changes, reselect it before recording. Choose an installed Windows speech
recognizer or run a local Whisper-compatible server and enter its loopback
base URL, model and language code. The default URL is
http://127.0.0.1:8178/v1. Whisper uses bounded utterances and stops when
recognition falls behind. A Live model receives audio directly after
consent, independently of the dictation engine.

Use **试听** to check voice and speed. **朗读回复** is optional. Windows
synthesis is the default. OpenAI cloud speech sends reply text to the
official speech endpoint and can incur charges. It needs a separate
OPENAI_API_KEY. A failed request falls back to Windows speech.
**保存本机偏好** stores device, recognizer, Whisper model and language,
voices and speed in the current user's registry. Cloud speech and the
custom Whisper URL apply to the current session only.

### Memory and task history

Open **记忆与历史** in the header. Both switches start off. Choose
**保存设置** to persist them independently. Turning a switch off leaves
existing records on disk. Delete individual entries or clear either collection
in its own tab. **新对话** resets the current conversation only.

- **启用长期记忆** sends the selected planner a bounded context of explicit
  preferences, application notes and successful or answered user requests.
  Use **偏好与应用备注** to save a preference or promote a recent task.
  Select a window first to save a note for its application. Preferences
  follow the model and endpoint. Application notes and recent tasks also use
  the verified executable path. All windows of the same executable share
  that scope, including different browser profiles and Feishu accounts.
  Full-screen requests have their own recent tasks. Each category keeps up
  to 12 entries per scope, each up to 200 characters, with a combined prompt
  limit of 1,500 characters. Live delegates receive scoped memory on approval.
  Live and independent Brain sessions ask before sharing saved context
  from the selected local planner profile. The Brain protocol allows up
  to 2,000 characters total across restored dialogue, transferred messages
  and memory. When space is tight, it keeps the end of each source.
  Remote requests are not added to the local planner's recent memory.
- With **连续追问** enabled, use **下次带入最近 6 条对话** to move final
  messages between chat, Live and different models. Review the destination
  and text before sending. This one-shot transfer holds at most six entries
  of 512 characters each, expires after 30 minutes of inactivity and never
  transfers action permissions. Turn off continuous follow-up or start
  **新对话** to clear it.
- **保存任务历史** stores up to 100 runs with task text, status, duration
  and up to 64 recent steps with available timing measurements. Search by
  text, date, mode or status. **载入预演** copies the original instruction
  to preview. Check your current model and sharing scope before starting.
  It replans from the current screen and never replays recorded clicks.
  Live runs keep a generic title and cannot be replayed. The archive itself
  is never included in planner context.

The local Windows library uses SQLite in the configured data directory
(`windows-library.sqlite3`). Windows DPAPI protects the record contents for
the current user. It stores no screenshots, audio, action arguments or model
replies. User instructions can themselves contain private data. Avoid secrets
even though the client filters recognized credentials.

### Recovering Live

The desktop client retries temporary connection loss, device interruptions,
suspend/resume and unexpected worker exits with delays of 1, 2 and 4
seconds. Esc cancels the wait. Each retry starts a new worker and asks
again before sharing or control. Verify the original window list and
the status of any interrupted work. The client discards pending audio,
tool references, task plans and authorizations. It never repeats a write
or restores windows added after the initial selection. Manual stop,
expiry, denial and invalid configuration do not schedule a retry.

Opt in to **重连后附带最近 6 条对话** before starting to send up to six
final transcript fragments of 512 characters each after renewed consent.
This is conversational context only. A restored conversation needs new
speech before the realtime model can request an action or a delegated job.
If a selected microphone changes identity, reselect it in voice settings.

### Live voice guidance, window collaboration and delegation

Choose **Live · 实时指导**. Choose a window for private sharing or leave
the box unchecked for the entire display. Review the sharing prompt before
approving. This mode only explains and draws. With a realtime model,
enable **播放 Live 模型原声** for streaming PCM playback on the default
Windows output device. This option takes precedence over **朗读回复**.
Use headphones to reduce echo. The player discards queued speech on a
provider interruption or speech-start event. If the device fails or the
queue fills, playback stops and the text channel stays available. No audio
is written to disk. Leave native playback off for the existing text-to-speech
route. Use the tray stop command or press Esc twice to end
the session. Each session has the configured `max_seconds` limit (120 seconds
by default). The next session requires fresh permission.

Choose **Live · 全局控制（需授权）** only when the task needs the real
mouse or keyboard. This mode shares the entire selected display and requires
a realtime model. After separate sharing and control consent, review each
click, double click, drag, scroll, text insertion or shortcut. Press **Y**
to approve one command. Moving the mouse can interrupt input. This mode
can affect other applications, including the foreground app receiving keys.
The private window modes never escalate to global control.

Live Drive accepts up to 12 related commands per tool call. Live window
control accepts up to 12 distinct control references from the same lookup.
A text read or selection insertion needs its own request. Each batch is validated before the first
step. Each action still passes through the gate. Refusal, stale references
or interruption stop the rest and report the number completed.

Choose **Live · 单窗口操作** to let a realtime model request specific actions.
Select one window, review the microphone and window sharing prompt, then
authorize background control. The model can request pages of enabled control
names, roles and bounds from that window. The default policy asks for
each input. To edit a selection, ask Live to insert text at the caret or
replace only the selected range. The insert operation checks the selection
again after confirmation and refuses controls exposing only whole-field
replacement. The separate type operation still replaces a whole field.
Review the target and the entire proposed text. Declining leaves the conversation open. Detected speech
cancels a pending request. An already dispatched action cannot be undone.

Control references expire on a new lookup, interruption or operation.
The client rechecks the target before dispatch and rejects moved controls.
Standard Win32 buttons and edit fields use targeted messages to avoid
activating the window. Other providers and the confirmation panel may take
focus. Window actions have no global keyboard, pointer or pixel-click fallback.
If more than two seconds of unsent microphone blocks accumulate, streaming
stops so stale speech cannot continue to drive new requests.

Choose **Live · 跨窗口协作** to select a starting window and up to three
additional windows. Use the numbers shown in the panel when speaking, for
example “读取窗口 1 的订单编号，切换到窗口 2，填入订单编号，先别提交。”
The window list stays local. The realtime model learns the number of
windows and the current index. Review the destination before approving a
switch. A new capture buffer and control table replace the previous ones.
Earlier content remains in the conversation and can inform later requests.
By default one window is captured at a time. If a separate dialog opens, ask Live
to discover another window of the current app. Pick it in the local prompt
and confirm the switch separately. The picker offers visible windows of that process
and directly owned popups from another process, explicitly labeled
**其他进程**. Ownership is checked again on approval. Adding a popup
still requires a separate switch before sharing, up to four windows total. Switching away before closing a
shared dialog keeps the session open. Losing the active window ends sharing.

Enable **联合画面** before starting to continuously share all selected
windows. The active window occupies the top left at its original capture
scale. Each other window has a numbered, read-only preview on the right.
This can increase image costs. The model only gets actionable control
references for the active window. It must switch and look up controls
again before acting on another one. Restart Live to change the approved
window set. The client uses isolated per-window captures and stops on
capture failure. It never substitutes a desktop screenshot.

Both window modes support delegation. Configure a real planner in **模型和密钥**
and supply its key through the project environment. Review the ordered plan
before approving it. One job can visit up to eight stages in selected windows,
including a return to an earlier window. With both **联合画面** and
**任务授权**, approval covers the listed switches in the reviewed plan.
Ad hoc switches still ask. A declined switch or incomplete stage pauses
the workflow. The panel shows stage progress and completion summaries.
The planner receives task text, the active window's control table, action
history and short results from completed stages. It can press controls,
scroll over a uniquely identified element, replace writable fields and use
selection shortcuts and insertion after targeting a native editor. Each
stage starts with fresh planner state. The
realtime model receives the outcome. Ask for status or use **停止委派任务，保留 Live**.
Live can keep up to 16 pending task notes in the session without executing them.
Ending Live stops both the workflow and the conversation.

An interrupted workflow retains confirmed stages in the current session.
Use **从未完成的阶段继续委派** or say “继续委派” and review the remaining
plan. Completed stages are skipped. If the incomplete stage may already
have pressed a control or written text, review it manually. Freefall blocks
replay and new delegations in that case. After verifying or completing the
entire stage yourself, choose **核对可能已执行的阶段** and confirm. That
marks just this stage complete. Review and resume the remaining plan
separately. The model cannot mark a stage manually completed. A transport
failure before the first command permits one fresh planning attempt per
stage. It may incur an extra request. Closing Live discards the checkpoint.

**视觉辅助** is off by default. Enable it only with an image-capable planner.
It allows the app to send the current screenshot to that planner for visual
target lookup, independent result checks and delegated planning. A visual
point alone cannot authorize a private-window click. For a text-only planner,
leave this off. The realtime model still sees the shared screen as approved.

For applications with custom controls, Freefall reads UI Automation pattern
availability. Invoke, Toggle, SelectionItem and ExpandCollapse support press
actions. A writable Value pattern supports full field replacement. A control
can advertise these even when its type is Custom. The exact patterns, owner,
identity and bounds are checked again at dispatch. Password controls are
excluded. A canvas with no accessible children, a separate process or a
separate dialog may require manual interaction.

- Leave the Live model blank to use Windows dictation. Capture continues
  locally. Each final phrase goes to the ordinary planner with the current
  screen. One phrase can wait while the planner is busy. New speech replaces
  that pending phrase. Enable **连续追问** for context across these turns.
- Set a realtime provider in the panel or `FREEFALL_LIVE_PROVIDER` in
  `.env` to stream microphone audio and changing frames over one connection.
  The provider maintains its own context. The shared Live adapter supports
  Gemini Live, OpenAI Realtime and experimental Qwen Omni. Local-only speech
  settings block audio streaming.
- Qwen 3.5 Omni Flash Realtime can use the [regional endpoint](https://help.aliyun.com/zh/model-studio/omni-realtime-websocket-access)
  without a workspace ID. For Beijing, set `FREEFALL_LIVE_PROVIDER=qwen:qwen3.5-omni-flash-realtime`
  and `FREEFALL_DASHSCOPE_BASE_URL=https://dashscope.aliyuncs.com/api-ws/v1`.
  Live sends a fresh frame at the start of each Qwen speech turn even when the screen stays still.
  Qwen 3.8 needs the [workspace ID](https://help.aliyun.com/zh/model-studio/obtain-the-app-id-and-workspace-id)
  in the realtime URL. See [the example settings](../../.env.example).
  Windows reuses the project's `OPENAI_COMPATIBLE_API_KEY` when both URLs
  belong to the same official DashScope region and any workspace IDs match.
  An explicit `DASHSCOPE_API_KEY` takes precedence. The launcher keeps the
  original key in one place.

### Single-window controls

Browser and embedded web views use their accessibility representation of
the DOM. Static text nodes and custom controls exposing the text pattern
can be read after approval. If a page replaces a node, only its annotation
may follow a unique sibling replacement with matching identity metadata.
Writes require a fresh lookup. A canvas without accessible children still
requires manual interaction. Excel supports one exact merged selection
as a literal value. PowerPoint supports a single-level group with one
text-capable child. Multiple possible text targets are refused.


When you share a window, a separate helper reads up to 150 visible elements
from that window for the planner. It shares names, roles, geometry and
enabled state. It skips password controls and omits field values from
discovery. After an approved write it can compare the value locally and
report whether it matched.
The helper verifies process, window, runtime identity, name and position
before a background action. A stale target or a timeout fails the request.
Only active anchors are checked for movement, at most four times a second.
A kept mark
can continue to follow after capture ends, until cleared or invalidated.
Apps with custom-rendered interfaces may expose few or no UIA controls.

Some browsers and desktop web clients populate their accessibility tree
only after the first query. Freefall takes one additional sample for a fast
initial read and refreshes stale control tables even on a static screen.
When a new value is slow to appear, verification polls the same control
without repeating the write.

For Feishu, Chrome, Edge and other web views the helper walks the raw
accessibility tree, includes the nearest named parent and reports tab or
list selection when available. Live background mode can request the visible
text of a readable document or edit field. Each read requires separate
approval and sends up to 1,500 characters to Live. Text replacement requires
a writable Value pattern. A custom editor can be readable but lack this
pattern. Freefall will not simulate a paste or press Enter as a fallback.

The desktop [Office object model](https://learn.microsoft.com/windows/win32/api/oleacc/nf-oleacc-accessibleobjectfromwindow)
is bound to the selected window. To edit a selection, first select it
in Office, then use **后台** or **Live** window control. Verify the
destination and text in the confirmation. Selection changes invalidate
the pending replacement. The helper reads back the new value locally.

- Word replaces the main document selection or inserts at the caret.
- Excel writes a single editable cell or an exact rectangle of up to
  256 cells. Supply tab-separated columns and newline-separated rows.
  Values are literal text, including leading zeros and formula-like input.
  Merged cells, existing formulas and protected sheets are excluded.
- PowerPoint replaces the entire text of one selected text shape on the
  current slide. Rich formatting may change.

Web versions of Office depend on browser accessibility support.

### Verification

For a Windows smoke test, run `build\Freefall.exe --smoke` with the app
closed. It captures the real display offline, checks the scripted task and
pointer events, checks follow-up filtering and exercises drawing, replacement
and erasure in the overlays. It never requests microphone access or injects input. Exit code
zero indicates success. The Python tests in `tests/test_desktop.py` exercise
the gate, mapping, cancellation and worker lifetime with simulated inputs.

To test private capture and background delivery on an interactive Windows
desktop, run the following in PowerShell. The tests own their windows and
use an offline planner. The credential tests use a simulated vault.

```powershell
& ./clients/windows/desktop/test-voice.ps1
$env:FREEFALL_WINDOWS_E2E = "1"
.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider tests/test_desktop.py tests/test_desktop_actions.py tests/test_desktop_workflows.py tests/test_desktop_parity.py tests/test_desktop_guide.py tests/test_desktop_live.py tests/test_desktop_automation.py tests/test_desktop_env.py tests/test_desktop_keys.py tests/test_desktop_library.py tests/test_window_session.py
```

To exercise installed applications, build the desktop client first and
enable the separate suite below. It uses new, unsaved Word, Excel and PowerPoint
documents and local test pages in temporary Chrome and Edge profiles.
The tests close their windows and require no model key.

```powershell
$env:FREEFALL_WINDOWS_APPS = "1"
.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider tests/test_windows_apps.py
```

For the optional read-only Feishu check, also set `FREEFALL_FEISHU_HWND`
to the decimal handle of the visible Feishu main window. Run the same
command with `-k feishu`. It checks discovery and tracking without calling
any control or requesting text.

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
  rpds-py, websockets, numpy, onnxruntime). The build prints them; Smart App Control judges those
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
