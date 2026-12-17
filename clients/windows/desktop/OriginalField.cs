using System;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Automation;
using Map = System.Collections.Generic.Dictionary<string, object>;

namespace Freefall
{
    sealed partial class Automation
    {
        [StructLayout(LayoutKind.Sequential)]
        struct GuiInfo
        {
            public int Size, Flags;
            public IntPtr Active, Focus, Capture, Menu, Move, Caret;
            public NativeRect Rect;
        }

        [DllImport("user32.dll")] static extern bool GetGUIThreadInfo(uint thread, ref GuiInfo info);
        [DllImport("user32.dll")] static extern bool IsChild(IntPtr parent, IntPtr child);
        const uint EM_GETSEL = 0xb0, EM_REPLACESEL = 0xc2;
        [DllImport("user32.dll", EntryPoint="SendMessageW")]
        static extern IntPtr GetSelection(IntPtr control, uint message, out int start, out int end);
        [DllImport("user32.dll", EntryPoint="SendMessageW", CharSet=CharSet.Unicode)]
        static extern IntPtr SendText(IntPtr control, uint message, IntPtr undo, string text);
        static void ReplaceNative(IntPtr control, string text)
        {
            SendText(control, EM_REPLACESEL, new IntPtr(1), text);
        }

        public static object Identity(IntPtr hwnd, bool selfProbe = false)
        {
            int owner;
            uint thread = GetWindowThreadProcessId(hwnd, out owner);
            if (thread == 0 || (owner == Process.GetCurrentProcess().Id) != selfProbe) return null;
            using (var process = Process.GetProcessById(owner))
                return new { hwnd = hwnd.ToInt64(), thread, pid = owner,
                             started = new DateTimeOffset(process.StartTime).ToUnixTimeMilliseconds() };
        }

        const string OriginId = "origin:1";
        const int MaxText = 4096;
        string selectedText;

        object OriginalField(Map request, string op, Rect root)
        {
            if (op == "remember") {
                selectedText = null;
                pendingWrite = null;
                targets.Clear();
                selection = null;
                table = "origin";
                original = root;
                var info = new GuiInfo { Size = Marshal.SizeOf(typeof(GuiInfo)) };
                uint thread = Convert.ToUInt32(((Map)request["window"])["thread"]);
                if (!GetGUIThreadInfo(thread, ref info) || info.Focus == IntPtr.Zero ||
                    GetAncestor(info.Focus, 2) != handle) return new { error = "no_focus" };
                var node = AutomationElement.FocusedElement;
                if (node == null || !Inside(node)) node = AutomationElement.FromHandle(info.Focus);
                if (node == null || !Inside(node) || node.Current.IsPassword) return new { error = "unsupported" };
                var t = Inspect(node.GetUpdatedCache(capabilities), root);
                object pattern;
                if (t != null && t.Writable && (t.Kind == ControlType.Edit || t.Kind == ControlType.Document) &&
                    node.TryGetCurrentPattern(ValuePattern.Pattern, out pattern)) {
                    var range = RangeFor(t, OriginId, (ValuePattern)pattern);
                    if (range == null || range.Whole || range.End - range.Start > MaxText)
                        return new { error = "unsupported_selection" };
                    pendingWrite = range;
                    targets.Add(OriginId, t);
                    selectedText = range.Original.Substring(range.Start, range.End - range.Start);
                } else {
                    office = OfficePane.Bind(handle, pid);
                    if (office == null || office.SelectedText == null ||
                        (office.Pane != info.Focus && !IsChild(office.Pane, info.Focus)))
                        return new { error = "unsupported" };
                    selection = OriginId;
                    selectedText = office.SelectedText;
                }
                return new { length = selectedText.Length };
            }
            if (selectedText == null || original != root) return new { error = "stale_target" };
            if (op == "selection") return new { text = selectedText };
            selectedText = null;
            var text = request["text"] as string;
            if (String.IsNullOrEmpty(text) || text.Length > MaxText || text.IndexOf('\0') >= 0)
                return new { error = "invalid_text" };
            request["anchor"] = OriginId;
            return Action(request, selection == OriginId ? "el_type" : "commit_write", root);
        }
    }
}
