using System;
using System.Collections;
using System.Collections.Generic;
using System.Web.Script.Serialization;

namespace Freefall
{
    sealed partial class App
    {
        [System.Runtime.InteropServices.DllImport("user32.dll")]
        static extern bool GetWindowDisplayAffinity(IntPtr hwnd, out uint affinity);

        internal static void CheckStoredOptions()
        {
            var json = new JavaScriptSerializer();
            var first = DesktopOptions.Restore(null, false);
            if (!first.AutoUpdate || !DesktopOptions.Restore("{}", true).AutoUpdate)
                throw new InvalidOperationException("Missing startup update preference");
            first.AutoUpdate = false;
            if (DesktopOptions.Restore(json.Serialize(first), true).AutoUpdate)
                throw new InvalidOperationException("Lost disabled update preference");
            var now = DateTime.UtcNow;
            if (Updates.Due(now, now) || !Updates.Due(now.AddDays(-1), now))
                throw new InvalidOperationException("Unexpected update check frequency");
            if (first.ExecutionMode != "autonomous" ||
                DesktopOptions.Restore(json.Serialize(first), true).ExecutionMode != first.ExecutionMode)
                throw new InvalidOperationException("First-run mode did not persist");
            var legacy = DesktopOptions.Restore("{}", false);
            if (!legacy.Strict || !DesktopOptions.Restore(null, true).Strict ||
                !DesktopOptions.Restore("{\"Strict\":true}", true).Strict)
                throw new InvalidOperationException("Legacy options lost cautious mode");
            foreach (string modeName in new[] { "cautious", "smart", "autonomous" }) {
                var saved = new DesktopOptions { ExecutionMode = modeName };
                var restored = DesktopOptions.Restore(json.Serialize(saved), false);
                restored.Validate();
                if (restored.ExecutionMode != modeName) throw new InvalidOperationException("Execution mode changed");
            }
            if (!legacy.ProtectCapture) throw new InvalidOperationException("Missing capture protection default");
            legacy.ProtectCapture = false;
            if (json.Deserialize<DesktopOptions>(json.Serialize(legacy)).ProtectCapture)
                throw new InvalidOperationException("Capture preference did not round-trip");
        }

        void CheckPresentation()
        {
            CheckStoredOptions();
            var previous = options.ProtectCapture;
            try {
                foreach (bool protect in new[] { false, true }) {
                    options.ProtectCapture = protect;
                    ApplyAppearance();
                    uint affinity;
                    if (!GetWindowDisplayAffinity(handle, out affinity) || affinity != (protect ? 0x11u : 0u))
                        throw new InvalidOperationException("Capture preference did not reach the panel");
                }
            } finally {
                options.ProtectCapture = previous;
                ApplyAppearance();
            }
            var original = options.Theme;
            try {
                foreach (int theme in new[] { 0, 1, 2 }) {
                    options.Theme = theme;
                    ApplyAppearance();
                    panel.UpdateLayout();
                    if (Get<System.Windows.Controls.Border>("Card").Background != panel.FindResource("Surface"))
                        throw new InvalidOperationException("Stale theme");
                }
                if (mode.Items.Count != Enum.GetValues(typeof(Mode)).Length)
                    throw new InvalidOperationException("Missing task modes");
                var tabs = Get<System.Windows.Controls.Primitives.UniformGrid>("Modes");
                foreach (System.Windows.Controls.Button tab in tabs.Children) {
                    var target = (Mode)tab.Tag;
                    if (tab.IsEnabled != ((System.Windows.Controls.ComboBoxItem)mode.Items[(int)target]).IsEnabled)
                        throw new InvalidOperationException("Mode permissions out of sync");
                }
                ShowLevel(100);
                ResetLevel();
                foreach (System.Windows.Controls.Border bar in Get<System.Windows.Controls.Primitives.UniformGrid>("Wave").Children)
                    if (bar.Height != RestHeight) throw new InvalidOperationException("Stale audio meter");
            } finally {
                options.Theme = original;
                ApplyAppearance();
            }
        }
    }

    static class Smoke
    {
        public static void CheckLibrary(LibraryView view)
        {
            var json = new JavaScriptSerializer();
            var sample = new { title = "桌面测试", at = 42, mode = "预演", status = "done", seconds = 2.5,
                replayable = true, steps = new[] {
                    new object[] { "el_type", "shown", 2.1, new object[] { 1, 2, 3, 4, null, null } }
                } };
            var row = json.Deserialize<Dictionary<string, object>>(json.Serialize(sample));
            view.SetHistory(new[] { row });
            if (view.Search("missing").Contains("el_type") || !view.Search("桌面").Contains("推理 3ms"))
                throw new InvalidOperationException("History search or timing display failed");
        }

        static void CheckUpdateHandoff()
        {
            var current = new Version(Updates.Version);
            string next = new Version(current.Major, current.Minor, current.Build + 1).ToString();
            string folder = System.IO.Path.Combine(Updates.Root, Guid.NewGuid().ToString("N"));
            System.IO.Directory.CreateDirectory(folder);
            try {
                var bytes = System.Text.Encoding.UTF8.GetBytes("offline handoff fixture");
                string path = System.IO.Path.Combine(folder, "Freefall-Windows-" + next + "-x64.msi");
                System.IO.File.WriteAllBytes(path, bytes);
                using (var sha = System.Security.Cryptography.SHA256.Create()) {
                    var digest = BitConverter.ToString(sha.ComputeHash(bytes)).Replace("-", "").ToLowerInvariant();
                    Updates.Launch(folder, next, digest, false);
                }
                if (System.IO.File.Exists(path)) throw new InvalidOperationException("Cancelled update left an installer");
            } finally { Updates.Clean(folder); }
        }

        public static void CheckSettings()
        {
            CheckUpdateHandoff();
            var dialog = App.Load("Settings.xaml");
            var update = App.Load("Update.xaml");
            if (dialog.FindName("CheckUpdates") == null || update.FindName("Install") == null ||
                update.FindName("Progress") == null) throw new InvalidOperationException("Missing update controls");
            if (dialog.FindName("SpeechModels") == null || dialog.FindName("KeyFields") == null)
                throw new InvalidOperationException("Missing preference controls");
            var json = new JavaScriptSerializer();
            var prefs = json.Deserialize<DesktopOptions>(json.Serialize(new DesktopOptions()));
            prefs.Validate();
            if (Shortcut.Valid(System.Windows.Input.Key.V, 0) ||
                Shortcut.Valid(System.Windows.Input.Key.LeftAlt, System.Windows.Input.ModifierKeys.Control))
                throw new InvalidOperationException("Invalid hotkey accepted");
            var test = new ShortcutBindings();
            var live = new System.Collections.Generic.HashSet<int>();
            Func<int,Shortcut,bool> add = (id,key) => key.Key != System.Windows.Input.Key.F12 && live.Add(id);
            Action<int> remove = id => live.Remove(id);
            test.Replace(prefs.Keys, add, remove, null);
            var snapshot = new System.Collections.Generic.HashSet<int>(live);
            var draft = new DesktopOptions();
            draft.Keys[0].Key = System.Windows.Input.Key.F11;
            draft.Keys[1].Key = System.Windows.Input.Key.F12;
            bool saved = false, rejected = false;
            try { test.Replace(draft.Keys, add, remove, () => saved = true); }
            catch (ArgumentException) { rejected = true; }
            if (saved || !rejected || live.Count != 3 || !snapshot.SetEquals(live))
                throw new InvalidOperationException("Shortcut rollback failed");
            Array.Reverse(prefs.Keys);
            test.Replace(prefs.Keys, add, remove, () => saved = true);
            if (!snapshot.SetEquals(live) || !saved || test.Resolve(prefs.Keys, 1) != ShortcutAction.Stop) throw new InvalidOperationException("Shortcut swap failed");
            prefs.Keys[1] = prefs.Keys[0];
            try { prefs.Validate(); }
            catch (ArgumentException) { return; }
            throw new InvalidOperationException("Duplicate hotkey accepted");
        }

        public static void CheckVoice()
        {
            using (var input = new AudioPipe()) {
                input.Feed(new byte[] { 1, 2 });
                input.Feed(new byte[] { 3, 4 });
                input.Finish();
                var buffer = new byte[3];
                if (input.Read(buffer, 0, 3) != 3 || buffer[2] != 3 ||
                    input.Read(buffer, 0, 3) != 1 || buffer[0] != 4 || input.Read(buffer, 0, 1) != 0)
                    throw new InvalidOperationException("Audio stream did not drain correctly");
            }
        }

        static void CheckHistory()
        {
            var json = new JavaScriptSerializer();
            var payload = new { scope = "test", as_of = 100, ttl = 30, rows = new[] {
                new object[] { 69, "expired", "old" }, new object[] { 95, "question", "answer" }
            }};
            var packet = json.Deserialize<Dictionary<string, object>>(json.Serialize(payload));
            var turns = new FollowUps(packet, 2);
            if (turns.Request(0) != null || turns.Request(2) == null || turns.Count != 1 ||
                !turns.Summary().Contains("answer") || turns.Summary().Contains("expired"))
                throw new InvalidOperationException("Follow-up filtering failed");
        }

        public static void Check(Ink ink, System.Drawing.Rectangle monitor)
        {
            CheckHistory();
            var bounds = new ArrayList { monitor.Left, monitor.Top, monitor.Width, monitor.Height };
            int x = monitor.Width / 2, y = monitor.Height / 2;
            var origin = new ArrayList { x, y };
            var area = new ArrayList { x, y, 50, 50 };
            var step = new Dictionary<string, object> {
                { "id", "nav" }, { "n", 1 }, { "label", "打开设置" }, { "keep", true }, { "color", "#ff6233aa" }
            };
            ink.Clear();
            ink.Draw("box", bounds, area, null, "moving");
            var offsets = new Dictionary<string, object> { { "moving", new ArrayList { 100, 0 } } };
            ink.Pause(true);
            if (ink.Visible || ink.Count != 1) throw new InvalidOperationException("Hidden mark lost");
            ink.Follow(offsets, bounds);
            ink.Pause(false);
            if (!ink.Visible) throw new InvalidOperationException("Mark failed to resume");
            ink.Draw("erase", bounds, area);
            if (ink.Count != 1) throw new InvalidOperationException("Mark stayed at stale coordinates");
            ink.Draw("erase", bounds, new ArrayList { x+100, y, 50, 50 });
            if (ink.Count != 0) throw new InvalidOperationException("Mark did not follow control");
            ink.Draw("box", bounds, area, step, "removed");
            ink.Pause(true);
            ink.Follow(offsets, bounds);
            ink.Pause(false);
            if (ink.Visible) throw new InvalidOperationException("Lost anchor reappeared");
            if (ink.Count != 0) throw new InvalidOperationException("Removed control still marked");
            ink.Draw("step", bounds, origin, step);
            ink.Draw("box", bounds, area, step);
            if (ink.Count != 1 || !ink.Kept) throw new InvalidOperationException("Replacement failed");
            ink.Draw("ellipse", bounds, new ArrayList { 0, 0, 25, 25 });
            ink.Draw("erase", bounds, area);
            if (ink.Count != 1 || ink.Kept) throw new InvalidOperationException("Area erase failed");
            ink.Draw("step", bounds, origin, step);
            ink.Draw("erase", bounds, new ArrayList(), new Dictionary<string, object> { { "id", "nav" } });
            if (ink.Count != 1 || ink.Kept) throw new InvalidOperationException("Named erase failed");
            ink.Draw("answer", bounds, origin, new Dictionary<string, object> { { "text", new string('字', 3000) } });
            ink.Draw("clear", bounds, new ArrayList());
            if (ink.Visible || ink.Count != 0) throw new InvalidOperationException("Clear failed");
            ink.Draw("answer", bounds, new ArrayList(),
                     new Dictionary<string, object> { { "text", "## 离线演示\n- 标注与步骤\n~~~\nFreefall\n~~~" } });
            ink.Draw("step", bounds, new ArrayList { x + 80, y }, step);
            int offset = 80;
            foreach (string shape in new[] { "pen", "marker", "stroke" }) {
                ink.Draw(shape, bounds, new ArrayList { x - 90, y + offset, x, y + offset + 12, x + 90, y + offset },
                    new Dictionary<string, object> { { "speed", 500 } });
                offset += 32;
            }
            ink.Draw("circle", bounds, new ArrayList { x, y, 48, 48 });
            ink.Draw("arrow", bounds, new ArrayList { x - 120, y - 120, x - 36, y - 36 });
            ink.Draw("highlight", bounds, new ArrayList { x - 68, y - 68, 136, 136 });
        }
    }
}
