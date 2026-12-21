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
    sealed partial class Automation
    {
        [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr value);
        [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out int pid);
        [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
        [DllImport("user32.dll")] static extern bool IsIconic(IntPtr h);
        [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h, out NativeRect rect);
        [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr h, int flag);
        [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
        struct NativeRect { public int Left, Top, Right, Bottom; }

        // Translate standard UIA ControlType metadata to the shared element schema.
        static readonly Dictionary<ControlType, string> roles = new Dictionary<ControlType, string> {
            { ControlType.Menu, "AXMenu" }, { ControlType.Window, "AXWindow" },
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
            var cache = new CacheRequest { TreeFilter = System.Windows.Automation.Automation.RawViewCondition };
            // Fetch properties with the traversal, avoiding multiple cross-process
            // calls per node. Current() refreshes this cache before every action.
            cache.Add(AutomationElement.ProcessIdProperty);
            cache.Add(AutomationElement.NativeWindowHandleProperty);
            cache.Add(AutomationElement.IsPasswordProperty);
            cache.Add(AutomationElement.IsOffscreenProperty);
            cache.Add(AutomationElement.ControlTypeProperty);
            cache.Add(AutomationElement.ClassNameProperty);
            cache.Add(AutomationElement.BoundingRectangleProperty);
            cache.Add(AutomationElement.NameProperty);
            cache.Add(AutomationElement.AutomationIdProperty);
            cache.Add(AutomationElement.IsEnabledProperty);
            cache.Add(AutomationElement.IsContentElementProperty);
            cache.Add(AutomationElement.IsKeyboardFocusableProperty);
            cache.Add(AutomationElement.HasKeyboardFocusProperty);
            cache.Add(SelectionItemPattern.IsSelectedProperty);
            cache.Add(AutomationElement.IsTextPatternAvailableProperty);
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
            public AutomationElement Node, Parent;
            public int[] Runtime;
            public ControlType Kind;
            public string Name, Role, Id, Dialog, Layer;
            public AutomationPattern Press;
            public bool Writable, Readable;
            public bool? Selected;
            public Rect Box;
        }

        readonly Dictionary<string, Target> targets = new Dictionary<string, Target>();
        IntPtr handle;
        int pid;
        Rect original;
        string table;
        OfficePane office;
        string selection;
        readonly TreeWalker walker = TreeWalker.RawViewWalker;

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

        static bool NativeEditor(string name)
        {
            return String.Equals(name, "Edit", StringComparison.OrdinalIgnoreCase) ||
                (name != null && name.StartsWith("RichEdit", StringComparison.OrdinalIgnoreCase));
        }

        Target Inspect(AutomationElement node, Rect root)
        {
            var info = node.Cached;
            if (info.ProcessId != pid || info.IsPassword || info.IsOffscreen) return null;
            var kind = info.ControlType;
            Rect box = info.BoundingRectangle;
            if (box.IsEmpty || box.Width < 1 || box.Height < 1 || !root.Contains(box)) return null;
            var press = pressPatterns.FirstOrDefault(pair => true.Equals(node.GetCachedPropertyValue(pair.Key))).Value;
            bool field = true.Equals(node.GetCachedPropertyValue(AutomationElement.IsValuePatternAvailableProperty));
            bool writable = field && false.Equals(node.GetCachedPropertyValue(ValuePattern.IsReadOnlyProperty, true));
            string role;
            if (!roles.TryGetValue(kind, out role)) {
                if (!field && press == null) {
                    if (String.IsNullOrWhiteSpace(info.Name) || !info.IsContentElement && !info.IsKeyboardFocusable) return null;
                    role = "AXGroup";
                } else {
                    role = field ? "AXTextField" : press == TogglePattern.Pattern ? "AXCheckBox" :
                        press == SelectionItemPattern.Pattern ? "AXRow" :
                        press == ExpandCollapsePattern.Pattern ? "AXDisclosureTriangle" : "AXButton";
                }
            }
            return new Target { Node = node, Runtime = node.GetRuntimeId(), Kind = kind, Role = role,
                Selected = node.GetCachedPropertyValue(SelectionItemPattern.IsSelectedProperty, true) as bool?,
                Readable = (kind == ControlType.Text && !String.IsNullOrEmpty(info.Name)) ||
                    ((kind == ControlType.Edit || kind == ControlType.Document || kind == ControlType.Custom) &&
                     true.Equals(node.GetCachedPropertyValue(AutomationElement.IsTextPatternAvailableProperty))),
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
            if (root != new Rect(b[0], b[1], b[2], b[3])) return new { error = "window_changed" };
            var keep = new HashSet<string>(((ArrayList)request["keep"]).Cast<string>());
            foreach (var id in targets.Keys.Where(id => !keep.Contains(id)).ToArray()) targets.Remove(id);
            pendingWrite = null;
            original = root;
            table = (string)request["table"];
            office = OfficePane.Bind(handle, pid);
            selection = null;
            // Carry the nearest labelled control through layout-only nodes.
            // Many providers expose its caption again as a nested Text node.
            var nodes = new LinkedList<Tuple<AutomationElement, Target>>();
            var rows = new List<object>();
            nodes.AddLast(Tuple.Create(AutomationElement.FromHandle(handle), (Target)null));
            int limit = (int)request["limit"], visited = 0;
            NativeRect r;
            if (office != null && office.Edit != null && limit > 0 && GetWindowRect(office.Pane, out r)) {
                var pane = Rect.Intersect(root, new Rect(r.Left, r.Top, r.Right-r.Left, r.Bottom-r.Top));
                if (!pane.IsEmpty && pane.Width > 0 && pane.Height > 0) {
                    selection = table + ":1";
                    rows.Add(new { n = 1, role = "AXTextField", actions = new[] { "type" },
                        edit = office.Edit, title = office.Label, enabled = true,
                        x = pane.Left-root.Left, y = pane.Top-root.Top, w = pane.Width, h = pane.Height });
                }
            }
            // Breadth-first with independent caps on visited providers and results.
            var clock = Stopwatch.StartNew();
            int container = 0;
            // Leave room for the RPC envelope in desktop.MAX_LINE. Count
            // encoded rows incrementally, including JSON escaping.
            const int maxRowsBytes = 120 * 1024;
            var json = new JavaScriptSerializer();
            int bytes = Encoding.UTF8.GetByteCount(json.Serialize(rows));
            while (nodes.Count > 0 && rows.Count < limit && visited < limit * 4 && clock.ElapsedMilliseconds < 1200) {
                container++;
                var entry = nodes.First.Value;
                nodes.RemoveFirst();
                var parent = entry.Item1;
                var owner = entry.Item2;
                // Web views can replace an entire subtree while it is being enumerated.
                // Skip that stale branch and continue with the other queued containers.
                try {
                    if (parent.Current.ProcessId != pid || parent.Current.IsPassword) continue;
                    for (var node = walker.GetFirstChild(parent, capabilities); node != null; node = walker.GetNextSibling(node, capabilities)) {
                        if (++visited > limit * 4 || rows.Count >= limit || clock.ElapsedMilliseconds >= 1200) break;
                        var info = node.Cached;
                        if (info.ProcessId != pid || info.IsPassword || info.ControlType == ControlType.TitleBar) continue;
                        // Breadth-first descent starts at the verified root. Check
                        // each HWND boundary once. Virtual descendants inherit it.
                        if (info.NativeWindowHandle != 0 && GetAncestor(new IntPtr(info.NativeWindowHandle), 2) != handle) continue;
                        Target t = Inspect(node, root);
                        if (t != null) {
                            t.Parent = parent;
                            t.Dialog = t.Kind == ControlType.Window ? t.Name : owner == null ? null : owner.Dialog;
                            t.Layer = t.Kind == ControlType.Window ? "dialog" : t.Kind == ControlType.Menu ? "menu" :
                                owner == null ? null : owner.Layer;
                        }
                        var next = Tuple.Create(node, t != null && (t.Name.Length > 0 || t.Layer != null) ? t : owner);
                        // Traverse transient UI ahead of ordinary layout containers, preserving sibling order.
                        if (t != null && (t.Kind == ControlType.Window || t.Kind == ControlType.Menu))
                            nodes.AddFirst(next);
                        else nodes.AddLast(next);
                        if (t == null) continue;
                        if (t.Kind == ControlType.Text && t.Press == null && !t.Writable && owner != null &&
                            owner.Name == t.Name && owner.Box.Contains(t.Box)) continue;
                        int n = rows.Count + 1;
                        var actions = new List<string>();
                        if (t.Press != null) actions.Add("press");
                        if (t.Writable) actions.Add("type");
                        if (t.Writable && t.Kind == ControlType.Edit && info.NativeWindowHandle != 0 &&
                            NativeEditor(info.ClassName))
                            actions.Add("focus");
                        string pattern = t.Press == SelectionItemPattern.Pattern ? "select" :
                            t.Press == ExpandCollapsePattern.Pattern ? "expand" :
                            t.Press == TogglePattern.Pattern ? "toggle" : t.Press == InvokePattern.Pattern ? "invoke" : null;
                        string label = String.IsNullOrWhiteSpace(t.Name) ? t.Id : t.Name;
                        string role = office != null && office.IsSheet && t.Kind == ControlType.DataItem && t.Writable ? "AXCell" : t.Role;
                        var row = new { n, role, actions, selected = t.Selected, readable = t.Readable,
                            container, pattern, focused = info.HasKeyboardFocus, named = !String.IsNullOrWhiteSpace(t.Name), layer = t.Layer,
                            dialog = t.Dialog == null ? null : t.Dialog.Substring(0, Math.Min(96, t.Dialog.Length)),
                            ancestor = owner == null ? "" : owner.Name.Substring(0, Math.Min(96, owner.Name.Length)),
                            title = label.Substring(0, Math.Min(96, label.Length)),
                            enabled = info.IsEnabled, x = t.Box.Left-root.Left, y = t.Box.Top-root.Top,
                            w = t.Box.Width, h = t.Box.Height };
                        bytes += 1 + Encoding.UTF8.GetByteCount(json.Serialize(row));
                        if (bytes > maxRowsBytes) return new { elements = rows, truncated = true };
                        rows.Add(row);
                        targets.Add(table + ":" + n, t);
                    }
                } catch (ElementNotAvailableException) { }
                  catch (COMException) { }
            }
            return new { elements = rows, truncated = nodes.Count > 0 || rows.Count >= limit };
        }

        // Re-rendered browser and embedded web controls lose their runtime ID.
        // Recover geometry only, never replace the action handle in targets.
        Target Replacement(Target old, Rect root, ref int remaining)
        {
            if (remaining <= 0 || old.Parent == null || !Inside(old.Parent) ||
                (String.IsNullOrEmpty(old.Id) && String.IsNullOrWhiteSpace(old.Name))) return null;
            Target unique = null;
            for (var node = walker.GetFirstChild(old.Parent, capabilities); node != null;
                 node = walker.GetNextSibling(node, capabilities)) {
                if (--remaining < 0) return null; // incomplete search cannot establish uniqueness
                var candidate = Inspect(node, root);
                if (candidate == null || candidate.Kind != old.Kind || candidate.Id != old.Id ||
                    candidate.Name != old.Name || candidate.Writable != old.Writable || candidate.Press != old.Press)
                    continue;
                if (unique != null || !Inside(candidate.Node)) return null;
                unique = candidate;
            }
            return unique;
        }

        object Track(Map request, Rect root)
        {
            var offsets = new Map();
            int remaining = 64; // shared sibling budget per 250 ms tracking tick
            foreach (string id in (ArrayList)request["keep"]) {
                try {
                    Target t = Current(id, root);
                    Target originalTarget;
                    if (t == null && targets.TryGetValue(id, out originalTarget))
                        t = Replacement(originalTarget, root, ref remaining);
                    if (t == null) continue;
                    Rect old = targets[id].Box;
                    offsets[id] = new[] { t.Box.X-old.X + (t.Box.Width-old.Width)/2,
                        t.Box.Y-old.Y + (t.Box.Height-old.Height)/2 };
                } catch (ElementNotAvailableException) { }
            }
            return new { offsets, bounds = new[] { root.Left, root.Top, root.Width, root.Height } };
        }

        // Poll a state change once per dispatched operation. A missing
        // acknowledgement must not be interpreted as permission to reissue it.
        static object VerifyChange(Func<bool> matches, string error)
        {
            var timer = Stopwatch.StartNew();
            do {
                if (matches()) return new { ok = true, verified = true };
                Thread.Sleep(ReadbackPollMs);
            } while (timer.ElapsedMilliseconds < ReadbackMs);
            return new { error };
        }

        // Retain one local snapshot only. The value never crosses the UIA pipe.
        sealed class WriteRange
        {
            public string Anchor, Original;
            public int Start, End;
            public bool Whole;
        }
        WriteRange pendingWrite;

        static WriteRange RangeFor(Target target, string id, ValuePattern value)
        {
            const int MaxLength = UInt16.MaxValue - 1;
            var original = value.Current.Value;
            if (original == null || original.Length > MaxLength) return null;
            var range = new WriteRange { Anchor = id, Original = original, End = original.Length, Whole = true };
            object pattern;
            var info = target.Node.Current;
            if (NativeEditor(info.ClassName) && info.NativeWindowHandle != 0) {
                int start, end;
                GetSelection(new IntPtr(info.NativeWindowHandle), EM_GETSEL, out start, out end);
                if (start < 0 || end < start || end > original.Length) return null;
                range.Start = start;
                range.End = end;
                range.Whole = false;
                return range;
            }
            if (!target.Readable || !target.Node.TryGetCurrentPattern(TextPattern.Pattern, out pattern)) return range;
            var document = (TextPattern)pattern;
            if (document.SupportedTextSelection == SupportedTextSelection.None) return range;
            var selection = document.GetSelection();
            if (selection.Length != 1) return null;
            var before = document.DocumentRange;
            var after = before.Clone();
            before.MoveEndpointByRange(System.Windows.Automation.Text.TextPatternRangeEndpoint.End, selection[0],
                System.Windows.Automation.Text.TextPatternRangeEndpoint.Start);
            after.MoveEndpointByRange(System.Windows.Automation.Text.TextPatternRangeEndpoint.Start, selection[0],
                System.Windows.Automation.Text.TextPatternRangeEndpoint.End);
            string prefix = before.GetText(MaxLength + 1), suffix = after.GetText(MaxLength + 1);
            if (prefix + selection[0].GetText(MaxLength + 1) + suffix != original) return null;
            range.Start = prefix.Length;
            range.End = original.Length - suffix.Length;
            range.Whole = false;
            return range;
        }

        object Action(Map request, string op, Rect root)
        {
            // Resolving an element may block in another process. Recheck on
            // this side of the pipe before invoking a mutating provider.
            bool guarded = request.ContainsKey("foreground") && (bool)request["foreground"];
            string id = (string)request["anchor"];
            if (selection != null && id == selection && op == "el_type" && root == original) {
                if (guarded && GetForegroundWindow() != handle) return new { error = "stale_target" };
                string reason = office.ReplaceSelection((string)request["text"]);
                if (reason != null) return new { error = reason };
                selection = null;
                return new { ok = true, verified = true };
            }
            Target t = Current(id, root);
            if (root != original || t == null || !id.StartsWith(table + ":", StringComparison.Ordinal) ||
                t.Box != targets[id].Box || !t.Node.Current.IsEnabled) return new { error = "stale_target" };
            if (op == "validate") return new { ok = true };
            if (op == "el_press" && t.Selected != targets[id].Selected) return new { error = "stale_target" };
            if ((op == "el_type" && !t.Writable) || (op == "el_press" && t.Press == null))
                return new { error = "unsupported_pattern" };
            if (op == "el_type" && office != null && office.IsSheet && t.Kind == ControlType.DataItem) {
                if (guarded && GetForegroundWindow() != handle) return new { error = "stale_target" };
                string error = office.Replace(t.Box, t.Name, (string)request["text"]);
                if (error != null) return new { error };
                return new { ok = true, verified = true };
            }
            // Standard Win32 proxies activate the window for both Toggle
            // and SetValue. Pass identity back for focus-free native input.
            var info = t.Node.Current;
            if (info.NativeWindowHandle != 0 &&
                ((op == "el_press" && (t.Kind == ControlType.Button || t.Kind == ControlType.CheckBox)
                    && String.Equals(info.ClassName, "Button", StringComparison.OrdinalIgnoreCase)) ||
                 ((op == "el_type" || op == "el_focus") && t.Writable && t.Kind == ControlType.Edit
                    && NativeEditor(info.ClassName))))
                return new { hwnd = info.NativeWindowHandle,
                    bounds = new[] { t.Box.Left, t.Box.Top, t.Box.Right, t.Box.Bottom } };
            object pattern;
            if (op == "read_text" && t.Readable && t.Kind == ControlType.Text) {
                // Chromium exposes rendered DOM text nodes as static UIA text.
                // Reuse the accessible label only on an explicitly approved read.
                if (t.Node.Current.IsOffscreen || Current(id, root) == null) return new { error = "stale_target" };
                return new { ok = true, text = t.Name.Substring(0, Math.Min(t.Name.Length, 1500)) };
            }
            if (op == "read_text" && t.Readable && t.Node.TryGetCurrentPattern(TextPattern.Pattern, out pattern)) {
                const int MaxVisibleChars = 1500;
                var visible = new StringBuilder();
                foreach (var range in ((TextPattern)pattern).GetVisibleRanges().Take(16)) {
                    if (visible.Length >= MaxVisibleChars) break;
                    visible.Append(range.GetText(MaxVisibleChars - visible.Length));
                }
                if (Current(id, root) == null) return new { error = "stale_target" };
                return new { ok = true, text = visible.ToString() };
            }
            if ((op == "el_type" || op == "prepare_write" || op == "commit_write") &&
                t.Writable && t.Node.TryGetCurrentPattern(ValuePattern.Pattern, out pattern)) {
                var value = (ValuePattern)pattern;
                if (value.Current.IsReadOnly) return new { error = "read_only" };
                string text = null;
                if (op != "el_type") {
                    var expected = pendingWrite;
                    pendingWrite = null;
                    var range = RangeFor(t, id, value);
                    if (range == null) return new { error = "unsupported_selection" };
                    if (op == "prepare_write") {
                        pendingWrite = range;
                        return new { effect = range.Whole ? "whole" : range.Start == range.End ? "caret" : "range" };
                    }
                    if (expected == null || expected.Anchor != id || expected.Original != range.Original ||
                        expected.Whole != range.Whole || expected.Start != range.Start || expected.End != range.End ||
                        t.Node.Current.IsPassword || !Inside(t.Node) || value.Current.Value != range.Original)
                        return new { error = "stale_target" };
                    text = range.Original.Substring(0, range.Start) + (string)request["text"] +
                        range.Original.Substring(range.End);
                } else text = (string)request["text"];
                if (guarded && GetForegroundWindow() != handle) return new { error = "stale_target" };
                if (op == "commit_write" && NativeEditor(info.ClassName) && info.NativeWindowHandle != 0)
                    ReplaceNative(new IntPtr(info.NativeWindowHandle), (string)request["text"]);
                else value.SetValue(text);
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
                if (guarded && GetForegroundWindow() != handle) return new { error = "stale_target" };
                if (pattern is TogglePattern) {
                    var toggle = (TogglePattern)pattern;
                    var before = toggle.Current.ToggleState;
                    toggle.Toggle();
                    return VerifyChange(() => toggle.Current.ToggleState != before, "unverified_toggle");
                }
                else if (pattern is SelectionItemPattern) {
                    var item = (SelectionItemPattern)pattern;
                    item.Select();
                    return VerifyChange(() => item.Current.IsSelected, "unverified_selection");
                }
                else if (pattern is InvokePattern) ((InvokePattern)pattern).Invoke();
                else if (pattern is ExpandCollapsePattern) {
                    var p = (ExpandCollapsePattern)pattern;
                    var before = p.Current.ExpandCollapseState;
                    if (before == ExpandCollapseState.Collapsed) p.Expand();
                    else if (before == ExpandCollapseState.Expanded) p.Collapse();
                    else return new { error = "unsupported_pattern" };
                    return VerifyChange(() => p.Current.ExpandCollapseState != before, "unverified_expansion");
                } else return new { error = "unsupported_pattern" };
            } else return new { error = "use type #N or press #N without moving focus" };
            return new { ok = true };
        }

        object Dispatch(Map request)
        {
            Rect root = VerifyWindow((Map)request["window"]);
            string op = (string)request["op"];
            if (op == "probe") {
                var window = AutomationElement.FromHandle(handle);
                return new { ok = window.Current.ProcessId == pid && walker.GetFirstChild(window) != null };
            }
            if (op == "remember" || op == "selection" || op == "insert") {
                if (!(bool)request["background"]) throw new InvalidOperationException();
                return OriginalField(request, op, root);
            }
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
