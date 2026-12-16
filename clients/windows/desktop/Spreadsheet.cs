using System;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows;

namespace Freefall
{
    // Office exposes a window-specific IDispatch via OBJID_NATIVEOM.
    // https://learn.microsoft.com/windows/win32/api/oleacc/nf-oleacc-accessibleobjectfromwindow
    // Bind once per UIA table, never via the globally active Excel instance.
    sealed class Spreadsheet
    {
        const uint NativeObjectModel = 0xfffffff0;
        delegate bool Visit(IntPtr hwnd, IntPtr data);
        [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr root, Visit callback, IntPtr data);
        [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr hwnd);
        [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr hwnd, int flag);
        [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hwnd, out int pid);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        static extern int GetClassName(IntPtr hwnd, StringBuilder value, int count);
        [DllImport("oleacc.dll")]
        static extern int AccessibleObjectFromWindow(IntPtr hwnd, uint id, ref Guid iid,
            [MarshalAs(UnmanagedType.IDispatch)] out object result);

        readonly IntPtr pane, root;
        readonly dynamic window;
        readonly object sheet;

        Spreadsheet(IntPtr root, IntPtr pane)
        {
            this.root = root;
            this.pane = pane;
            var iid = new Guid("00020400-0000-0000-C000-000000000046");
            object model;
            if (AccessibleObjectFromWindow(pane, NativeObjectModel, ref iid, out model) != 0 || model == null) return;
            window = model;
            sheet = window.ActiveSheet;
        }

        public static Spreadsheet Bind(IntPtr root, int pid)
        {
            IntPtr pane = IntPtr.Zero;
            var name = new StringBuilder(64);
            EnumChildWindows(root, delegate(IntPtr hwnd, IntPtr data) {
                int owner;
                if (IsWindowVisible(hwnd) && GetWindowThreadProcessId(hwnd, out owner) != 0 &&
                    owner == pid && GetClassName(hwnd, name, name.Capacity) > 0 && name.ToString() == "EXCEL7") {
                    pane = hwnd;
                    return false;
                }
                return true;
            }, IntPtr.Zero);
            return pane == IntPtr.Zero ? null : new Spreadsheet(root, pane);
        }

        public string Replace(Rect box, string address, string text)
        {
            if (window == null || sheet == null || !IsWindowVisible(pane) || GetAncestor(pane, 2) != root ||
                !Object.ReferenceEquals(sheet, window.ActiveSheet)) return "stale_target";
            dynamic cell = window.RangeFromPoint((int)(box.Left + box.Width / 2), (int)(box.Top + box.Height / 2));
            if (cell == null || !Object.ReferenceEquals(sheet, cell.Parent) || cell.Count != 1 ||
                cell.Address[false, false] != address || cell.MergeCells || cell.HasArray ||
                cell.Parent.Parent.ReadOnly) return "stale_target";
            // The type operation is literal text, including a leading '='.
            cell.Value2 = "'" + text;
            return !cell.HasFormula && String.Equals((string)cell.Value2, text, StringComparison.Ordinal)
                ? null : "unverified_value";
        }
    }
}
