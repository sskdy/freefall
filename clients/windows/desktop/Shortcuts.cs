using System;
using System.Linq;
using System.Windows.Input;
using System.Collections.Generic;
using Microsoft.Win32;
using System.Web.Script.Serialization;

namespace Freefall
{
    public sealed class Shortcut
    {
        public int KeyCode { get; set; }
        public int Modifiers { get; set; }
        [ScriptIgnore]
        public Key Key { get { return (Key)KeyCode; } set { KeyCode = (int)value; } }
        [ScriptIgnore]
        public ModifierKeys Mods { get { return (ModifierKeys)Modifiers; } set { Modifiers = (int)value; } }
        public static bool Valid(Key key, ModifierKeys mods)
        {
            if ((mods & (ModifierKeys.Control | ModifierKeys.Alt | ModifierKeys.Windows)) == 0 ||
                ((int)mods & ~15) != 0 || !Enum.IsDefined(typeof(Key), key)) return false;
            int vk = KeyInterop.VirtualKeyFromKey(key);
            return vk > 0 && key != Key.Escape && key != Key.LWin && key != Key.RWin &&
                   !(key >= Key.LeftShift && key <= Key.RightAlt);
        }

        public int Code() { return (KeyInterop.VirtualKeyFromKey(Key) << 16) | (int)Mods; }
        public override string ToString() { return new KeyGesture(Key, Mods).GetDisplayStringForCulture(
            System.Globalization.CultureInfo.InvariantCulture); }
    }

    public sealed class DesktopOptions
    {
        public string BrainUrl = "", ExcludedApps = "";
        public bool AllowDrive = true, LocalVoice, RequireWindow;
        public bool AutoUpdate = true;
        // Also used for legacy JSON without an execution mode and failed reads.
        public string ExecutionMode = "cautious";
        public bool Strict { get { return ExecutionMode == "cautious"; } }
        public PlannerProfile[] Profiles = new PlannerProfile[0];
        public bool ProtectCapture = true;
        public bool? ExcludeInk;
        public bool HideInkFromCapture() { return ProtectCapture && (ExcludeInk ?? Exclude); }
        public bool Tray, Single, Follow, Remember;
        public bool Buddy = true, Draw = true, Exclude = true;
        public int Tolerance, Theme = 2;
        public double Speed = 1;
        public Shortcut[] Keys = new[] { Key.Space, Key.V, Key.S }.Select(k =>
            new Shortcut { Key = k, Mods = ModifierKeys.Control | ModifierKeys.Alt }).ToArray();

        public void Validate()
        {
            if (ExecutionMode != "cautious" && ExecutionMode != "smart" && ExecutionMode != "autonomous")
                throw new ArgumentException("无效的任务执行模式");
            if (Keys == null || Keys.Length != 3 || Keys.Any(k => k == null || !Shortcut.Valid(k.Key, k.Mods)) ||
                Keys.Select(k => k.Code()).Distinct().Count() != Keys.Length)
                throw new ArgumentException("快捷键重复或无效，请重新录入。");
            if (Tolerance < 0 || Tolerance > 12 || Theme < 0 || Theme > 2 || !(Speed >= .5 && Speed <= 2))
                throw new ArgumentException("无效的桌面偏好");
        }

        const string Path = @"Software\Freefall\Desktop";
        const string Run = @"Software\Microsoft\Windows\CurrentVersion\Run";
        static string Launch { get { return "\"" + typeof(App).Assembly.Location + "\""; } }
        public static bool Startup {
            get { using (var key = Registry.CurrentUser.OpenSubKey(Run))
                return key != null && Launch.Equals(key.GetValue("Freefall")); }
        }

        internal static DesktopOptions Restore(string json, bool existingUser)
        {
            var value = json != null ? new JavaScriptSerializer().Deserialize<DesktopOptions>(json)
                : existingUser ? new DesktopOptions() : new DesktopOptions { ExecutionMode = "autonomous" };
            value.Validate();
            return value;
        }

        public static DesktopOptions Read()
        {
            using (var key = Registry.CurrentUser.OpenSubKey(Path))
            using (var setup = Registry.CurrentUser.OpenSubKey(App.SetupKey)) {
                bool existingUser = key != null || setup != null;
                var value = Restore(key == null ? null : key.GetValue("Options") as string, existingUser);
                // Persist before the wizard creates its own record on first launch.
                if (!existingUser) value.Save(Startup);
                return value;
            }
        }

        public void Save(bool startup)
        {
            Validate();
            bool change = startup != Startup;
            using (var key = Registry.CurrentUser.CreateSubKey(Path)) {
                var old = key.GetValue("Options");
                key.SetValue("Options", new JavaScriptSerializer().Serialize(this));
                try {
                    if (change) using (var run = Registry.CurrentUser.CreateSubKey(Run)) {
                        if (startup) run.SetValue("Freefall", Launch);
                        else if (Launch.Equals(run.GetValue("Freefall"))) run.DeleteValue("Freefall", false);
                    }
                } catch {
                    if (old == null) key.DeleteValue("Options", false);
                    else key.SetValue("Options", old);
                    throw;
                }
            }
        }
    }

    // Stored in this order in DesktopOptions.Keys.
    enum ShortcutAction { Unknown = -1, Panel, Talk, Stop }

    sealed class ShortcutBindings
    {
        readonly Dictionary<int, int> ids = new Dictionary<int, int>();

        public bool Contains(Shortcut key) { return ids.ContainsKey(key.Code()); }

        public ShortcutAction Resolve(Shortcut[] keys, int id)
        {
            return (ShortcutAction)Array.FindIndex(keys, key => {
                int registered;
                return ids.TryGetValue(key.Code(), out registered) && registered == id;
            });
        }

        public void ReleaseUnused(IEnumerable<int> keep, Action<int> remove)
        {
            foreach (int code in ids.Keys.Except(keep).ToArray()) {
                remove(ids[code]);
                ids.Remove(code);
            }
        }

        // Reserve new combinations before releasing any active shortcut. A
        // failed registration or registry write leaves all previous keys in place.
        public List<string> Replace(Shortcut[] keys, Func<int,Shortcut,bool> add, Action<int> remove, Action save)
        {
            var old = ids.Keys.ToArray();
            var failed = new List<string>();
            try {
                foreach (var key in keys) {
                    int code = key.Code();
                    if (ids.ContainsKey(code)) continue;
                    int id = 1;
                    while (ids.ContainsValue(id)) id++;
                    if (!add(id, key)) failed.Add(key.ToString());
                    else ids.Add(code, id);
                }
                if (save != null) {
                    if (failed.Count != 0) throw new ArgumentException("已占用，保留旧设置 · " + String.Join(", ", failed));
                    save();
                }
            } catch { ReleaseUnused(old, remove); throw; }
            ReleaseUnused(keys.Select(k => k.Code()), remove);
            return failed;
        }
    }

    sealed partial class App
    {
        DesktopOptions options = new DesktopOptions();
        readonly ShortcutBindings bindings = new ShortcutBindings();

        void Bind(DesktopOptions next, bool? startup)
        {
            next.Validate();
            const uint noRepeat = 0x4000;
            var failed = bindings.Replace(next.Keys,
                (id, key) => RegisterHotKey(handle, id, (uint)key.Mods | noRepeat, (uint)KeyInterop.VirtualKeyFromKey(key.Key)),
                id => UnregisterHotKey(handle, id), startup.HasValue ? new Action(() => next.Save(startup.Value)) : null);
            options = next;
            Get<System.Windows.Controls.TextBlock>("Shortcut").Text = failed.Count == 0 ?
                options.Keys[0].ToString() : "快捷键冲突";
            Get<System.Windows.Controls.TextBlock>("Shortcut").ToolTip = failed.Count == 0 ?
                "打开或收起面板" : "被占用 · " + String.Join(", ", failed);
            Btn("Mic").ToolTip = "按住 " + options.Keys[1] + " 说话";
            Get<System.Windows.Controls.CheckBox>("AutoSend").ToolTip = "从空输入框按住 " + options.Keys[1] + " 说话，松开后提交文字和截图。控制仍需授权。";
            Btn("Stop").Content = "停止任务  ·  " + options.Keys[2] + "  /  Esc × 2";
        }

        bool Held()
        {
            var key = options.Keys[1];
            return GetAsyncKeyState(KeyInterop.VirtualKeyFromKey(key.Key)) < 0 &&
                (Keyboard.Modifiers & key.Mods) == key.Mods;
        }
    }
}
