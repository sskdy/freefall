using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows;
using System.Windows.Automation;
using System.Web.Script.Serialization;
using Map = System.Collections.Generic.Dictionary<string, object>;

namespace Freefall
{
    // UI Automation providers are synchronous and can hang. This process has
    // no UI of its own. Its owner imposes a hard deadline on every request.
    sealed class Automation
    {
        [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr value);
        [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out int pid);
        [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
        [DllImport("user32.dll")] static extern bool IsIconic(IntPtr h);
        [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h, out NativeRect rect);
        [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr h, int flag);
        struct NativeRect { public int Left, Top, Right, Bottom; }

        // Translate standard UIA ControlType metadata to the shared element schema.
        static readonly Dictionary<ControlType, string> roles = new Dictionary<ControlType, string> {
            { ControlType.Button, "AXButton" }, { ControlType.CheckBox, "AXCheckBox" },
            { ControlType.RadioButton, "AXRadioButton" }, { ControlType.Edit, "AXTextField" },
            { ControlType.ComboBox, "AXComboBox" }, { ControlType.Hyperlink, "AXLink" },
            { ControlType.MenuItem, "AXMenuItem" }, { ControlType.TabItem, "AXTab" },
            { ControlType.ListItem, "AXRow" }, { ControlType.DataItem, "AXRow" },
            { ControlType.TreeItem, "AXDisclosureTriangle" }, { ControlType.Slider, "AXSlider" },
            { ControlType.SplitButton, "AXMenuButton" }, { ControlType.Text, "AXStaticText" },
            { ControlType.Document, "AXTextArea" }, { ControlType.HeaderItem, "AXColumn" }
        };

        // Ask each provider for its supported contracts in the same tree
        // traversal. Never inspect a field's current value to infer its type.
        static readonly KeyValuePair<AutomationProperty, AutomationPattern>[] pressPatterns = {
            new KeyValuePair<AutomationProperty, AutomationPattern>(AutomationElement.IsTogglePatternAvailableProperty, TogglePattern.Pattern),
            new KeyValuePair<AutomationProperty, AutomationPattern>(AutomationElement.IsSelectionItemPatternAvailableProperty, SelectionItemPattern.Pattern),
            new KeyValuePair<AutomationProperty, AutomationPattern>(AutomationElement.IsInvokePatternAvailableProperty, InvokePattern.Pattern),
            new KeyValuePair<AutomationProperty, AutomationPattern>(AutomationElement.IsExpandCollapsePatternAvailableProperty, ExpandCollapsePattern.Pattern)
        };

        static CacheRequest Capabilities()
        {
            var cache = new CacheRequest();
            foreach (var pair in pressPatterns) cache.Add(pair.Key);
            cache.Add(AutomationElement.IsValuePatternAvailableProperty);
            cache.Add(ValuePattern.IsReadOnlyProperty);
            return cache;
        }

        readonly CacheRequest capabilities = Capabilities();
        // Providers can acknowledge SetValue before their accessibility
        // snapshot updates. Only poll the readback, never reissue the write.
        const int ReadbackMs = 450, ReadbackPollMs = 30;
        sealed class Target
        {
            public AutomationElement Node;
            public int[] Runtime;
            public ControlType Kind;
            public string Name, Role, Id;
            public AutomationPattern Press;
            public bool Writable;
            public Rect Box;
        }

        readonly Dictionary<string, Target> targets = new Dictionary<string, Target>();
        IntPtr handle;
        int pid;
        Rect original;
        string table;
        Spreadsheet spreadsheet;
        readonly TreeWalker walker = TreeWalker.ControlViewWalker;

        Rect VerifyWindow(Map window)
        {
            var h = new IntPtr(Convert.ToInt64(window["hwnd"]));
            int owner;
            uint thread = GetWindowThreadProcessId(h, out owner);
            NativeRect r;
            if (thread == 0 || thread != Convert.ToUInt32(window["thread"]) || owner != (int)window["pid"] ||
                GetAncestor(h, 2) != h || !IsWindowVisible(h) || IsIconic(h) || !GetWindowRect(h, out r))
                throw new InvalidOperationException();
            using (var process = Process.GetProcessById(owner)) {
                long started = new DateTimeOffset(process.StartTime).ToUnixTimeMilliseconds();
                if (Math.Abs(started - Convert.ToInt64(window["started"])) > 1) throw new InvalidOperationException();
            }
            if (handle != IntPtr.Zero && (handle != h || pid != owner)) throw new InvalidOperationException();
            handle = h;
            pid = owner;
            return new Rect(r.Left, r.Top, r.Right-r.Left, r.Bottom-r.Top);
        }

        Target Inspect(AutomationElement node, Rect root)
        {
            var info = node.Current;
            if (info.ProcessId != pid || info.IsPassword || info.IsOffscreen) return null;
            var kind = info.ControlType;
            Rect box = info.BoundingRectangle;
            if (box.IsEmpty || box.Width < 1 || box.Height < 1 || !root.Contains(box)) return null;
            var press = pressPatterns.FirstOrDefault(pair => true.Equals(node.GetCachedPropertyValue(pair.Key))).Value;
            bool field = true.Equals(node.GetCachedPropertyValue(AutomationElement.IsValuePatternAvailableProperty));
            bool writable = field && false.Equals(node.GetCachedPropertyValue(ValuePattern.IsReadOnlyProperty, true));
            string role;
            if (!roles.TryGetValue(kind, out role)) {
                if (!field && press == null) return null;
                role = field ? "AXTextField" : press == TogglePattern.Pattern ? "AXCheckBox" :
                    press == SelectionItemPattern.Pattern ? "AXRow" :
                    press == ExpandCollapsePattern.Pattern ? "AXDisclosureTriangle" : "AXButton";
            }
            return new Target { Node = node, Runtime = node.GetRuntimeId(), Kind = kind, Role = role,
                Press = press, Writable = writable, Name = info.Name ?? "", Id = info.AutomationId ?? "", Box = box };
        }

        bool Inside(AutomationElement node)
        {
            // Verify ancestry again before an action or moving a mark. Virtual
            // controls need not have their own HWND.
            for (int level = 0; node != null && level < 64; level++, node = walker.GetParent(node)) {
                if (node.Current.ProcessId != pid) return false;
                var h = new IntPtr(node.Current.NativeWindowHandle);
                if (h != IntPtr.Zero) return GetAncestor(h, 2) == handle;
            }
            return false;
        }

        Target Current(string id, Rect root)
        {
            Target old;
            if (!targets.TryGetValue(id, out old)) return null;
            try {
                if (!Inside(old.Node)) return null;
                Target now = Inspect(old.Node.GetUpdatedCache(capabilities), root);
                return now != null && now.Kind == old.Kind && old.Name == now.Name && old.Id == now.Id &&
                    old.Press == now.Press && old.Writable == now.Writable &&
                    old.Runtime.SequenceEqual(now.Runtime) ? now : null;
            } catch (ElementNotAvailableException) { return null; }
              catch (COMException) { return null; }
              catch (InvalidOperationException) { return null; }
        }

        object Read(Map request, Rect root)
        {
            var b = ((ArrayList)request["bounds"]).Cast<object>().Select(Convert.ToDouble).ToArray();
            if (root != new Rect(b[0], b[1], b[2], b[3])) throw new InvalidOperationException();
            var keep = new HashSet<string>(((ArrayList)request["keep"]).Cast<string>());
            foreach (var id in targets.Keys.Where(id => !keep.Contains(id)).ToArray()) targets.Remove(id);
            original = root;
            table = (string)request["table"];
            spreadsheet = Spreadsheet.Bind(handle, pid);
            // Carry the nearest labelled control through layout-only nodes.
            // Many providers expose its caption again as a nested Text node.
            var nodes = new Queue<Tuple<AutomationElement, Target>>();
            var rows = new List<object>();
            nodes.Enqueue(Tuple.Create(AutomationElement.FromHandle(handle), (Target)null));
            int limit = (int)request["limit"], visited = 0;
            // Breadth-first with independent caps on visited providers and results.
            var clock = Stopwatch.StartNew();
            while (nodes.Count > 0 && rows.Count < limit && visited < limit * 4 && clock.ElapsedMilliseconds < 1200) {
                var entry = nodes.Dequeue();
                var parent = entry.Item1;
                var owner = entry.Item2;
                if (parent.Current.ProcessId != pid || parent.Current.IsPassword) continue;
                for (var node = walker.GetFirstChild(parent, capabilities); node != null; node = walker.GetNextSibling(node, capabilities)) {
                    if (++visited > limit * 4 || rows.Count >= limit || clock.ElapsedMilliseconds >= 1200) break;
                    if (node.Current.ProcessId != pid || node.Current.IsPassword) continue;
                    if (node.Current.ControlType == ControlType.TitleBar) continue;
                    Target t = Inspect(node, root);
                    if (t != null && !Inside(node)) continue;
                    nodes.Enqueue(Tuple.Create(node, t != null && t.Name.Length > 0 ? t : owner));
                    if (t == null) continue;
                    if (t.Kind == ControlType.Text && t.Press == null && !t.Writable && owner != null &&
                        owner.Name == t.Name && owner.Box.Contains(t.Box)) continue;
                    int n = rows.Count + 1;
                    targets.Add(table + ":" + n, t);
                    var actions = new List<string>();
                    if (t.Press != null) actions.Add("press");
                    if (t.Writable) actions.Add("type");
                    string label = String.IsNullOrWhiteSpace(t.Name) ? t.Id : t.Name;
                    string role = spreadsheet != null && t.Kind == ControlType.DataItem && t.Writable ? "AXCell" : t.Role;
                    rows.Add(new { n, role, actions, title = label.Substring(0, Math.Min(96, label.Length)),
                        enabled = node.Current.IsEnabled, x = t.Box.Left-root.Left, y = t.Box.Top-root.Top,
                        w = t.Box.Width, h = t.Box.Height });
                }
            }
            return new { elements = rows };
        }

        object Track(Map request, Rect root)
        {
            var offsets = new Map();
            foreach (string id in (ArrayList)request["keep"]) {
                try {
                    Target t = Current(id, root);
                    if (t == null) continue;
                    Rect old = targets[id].Box;
                    offsets[id] = new[] { t.Box.X-old.X + (t.Box.Width-old.Width)/2,
                        t.Box.Y-old.Y + (t.Box.Height-old.Height)/2 };
                } catch (ElementNotAvailableException) { }
            }
            return new { offsets, bounds = new[] { root.Left, root.Top, root.Width, root.Height } };
        }

        object Action(Map request, string op, Rect root)
        {
            string id = (string)request["anchor"];
            Target t = Current(id, root);
            if (root != original || t == null || !id.StartsWith(table + ":", StringComparison.Ordinal) ||
                t.Box != targets[id].Box || !t.Node.Current.IsEnabled) return new { error = "stale_target" };
            if ((op == "el_type" && !t.Writable) || (op == "el_press" && t.Press == null))
                return new { error = "unsupported_pattern" };
            if (op == "el_type" && spreadsheet != null && t.Kind == ControlType.DataItem) {
                string error = spreadsheet.Replace(t.Box, t.Name, (string)request["text"]);
                if (error != null) return new { error };
                return new { ok = true, verified = true };
            }
            // Standard Win32 proxies activate the window for both Toggle
            // and SetValue. Pass identity back for focus-free native input.
            var info = t.Node.Current;
            if (info.NativeWindowHandle != 0 &&
                ((op == "el_press" && (t.Kind == ControlType.Button || t.Kind == ControlType.CheckBox)
                    && String.Equals(info.ClassName, "Button", StringComparison.OrdinalIgnoreCase)) ||
                 (op == "el_type" && t.Kind == ControlType.Edit
                    && String.Equals(info.ClassName, "Edit", StringComparison.OrdinalIgnoreCase))))
                return new { hwnd = info.NativeWindowHandle,
                    bounds = new[] { t.Box.Left, t.Box.Top, t.Box.Right, t.Box.Bottom } };
            object pattern;
            if (op == "el_type" && t.Node.TryGetCurrentPattern(ValuePattern.Pattern, out pattern)) {
                var value = (ValuePattern)pattern;
                if (value.Current.IsReadOnly) return new { error = "read_only" };
                string text = (string)request["text"];
                value.SetValue(text);
                var elapsed = Stopwatch.StartNew();
                do {
                    if (t.Node.Current.IsPassword || !Inside(t.Node) || !t.Runtime.SequenceEqual(t.Node.GetRuntimeId()))
                        break;
                    if (String.Equals(value.Current.Value, text, StringComparison.Ordinal))
                        return new { ok = true, verified = true };
                    Thread.Sleep(ReadbackPollMs);
                } while (elapsed.ElapsedMilliseconds < ReadbackMs);
                return new { error = "unverified_value" };
            } else if (op == "el_press" && t.Node.TryGetCurrentPattern(t.Press, out pattern)) {
                if (pattern is TogglePattern) ((TogglePattern)pattern).Toggle();
                else if (pattern is SelectionItemPattern) ((SelectionItemPattern)pattern).Select();
                else if (pattern is InvokePattern) ((InvokePattern)pattern).Invoke();
                else if (pattern is ExpandCollapsePattern) {
                    var p = (ExpandCollapsePattern)pattern;
                    if (p.Current.ExpandCollapseState == ExpandCollapseState.Collapsed) p.Expand();
                    else if (p.Current.ExpandCollapseState == ExpandCollapseState.Expanded) p.Collapse();
                    else return new { error = "unsupported_pattern" };
                } else return new { error = "unsupported_pattern" };
            } else return new { error = "use type #N or press #N without moving focus" };
            return new { ok = true };
        }

        object Dispatch(Map request)
        {
            Rect root = VerifyWindow((Map)request["window"]);
            string op = (string)request["op"];
            if (op == "read") return Read(request, root);
            if (op == "track") return Track(request, root);
            if (!(bool)request["background"]) throw new InvalidOperationException();
            return Action(request, op, root);
        }

        void Serve()
        {
            SetThreadDpiAwarenessContext(new IntPtr(-4));
            var json = new JavaScriptSerializer();
            using (var input = new StreamReader(Console.OpenStandardInput(), Encoding.UTF8))
            using (var output = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)) { AutoFlush = true }) {
                string line;
                while ((line = input.ReadLine()) != null) {
                    try { output.WriteLine(json.Serialize(Dispatch(json.Deserialize<Map>(line)))); }
                    catch (Exception) { output.WriteLine("{\"failed\":true}"); }
                }
            }
        }

        public static int Run()
        {
            var thread = new Thread(() => new Automation().Serve());
            thread.SetApartmentState(ApartmentState.MTA);
            thread.Start();
            thread.Join();
            return 0;
        }
    }
}
