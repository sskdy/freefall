using System;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows;

namespace Freefall
{
    // Office exposes a window-specific IDispatch via OBJID_NATIVEOM.
    // https://learn.microsoft.com/windows/win32/api/oleacc/nf-oleacc-accessibleobjectfromwindow
    // Bind once per UIA table, never via the globally active application.
    sealed class OfficePane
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

        // These are Office's documented OBJID_NATIVEOM child window classes.
        const string Excel = "EXCEL7", Word = "_WwG", PowerPoint = "paneClassDC";
        // PowerPoint 16 also exposes the DocumentWindow on its MDI document
        // host when there is no separate paneClassDC child.
        const string PowerPointDocument = "mdiClass";
        const int MaxCells = 256, MaxSelectionChars = 4096;
        public string Edit, Label, SelectedText;
        public bool IsSheet { get { return sheet != null; } }
        Func<string, string> replace;

        OfficePane(IntPtr root, IntPtr pane, string kind, object model)
        {
            this.root = root;
            this.pane = pane;
            window = model;
            if (kind == Excel) {
                sheet = window.ActiveSheet;
                try { CaptureCells(); } catch (Exception) { /* Single UIA cells remain available. */ }
            } else if (kind == Word) CaptureWord();
            else CaptureSlide();
        }

        public static OfficePane Bind(IntPtr root, int pid)
        {
            OfficePane result = null;
            var name = new StringBuilder(64);
            EnumChildWindows(root, delegate(IntPtr hwnd, IntPtr data) {
                int owner;
                if (!IsWindowVisible(hwnd) || GetWindowThreadProcessId(hwnd, out owner) == 0 ||
                    owner != pid || GetClassName(hwnd, name, name.Capacity) <= 0) return true;
                string kind = name.ToString();
                if (kind != Excel && kind != Word && kind != PowerPoint && kind != PowerPointDocument) return true;
                try {
                    var iid = new Guid("00020400-0000-0000-C000-000000000046");
                    object model;
                    if (AccessibleObjectFromWindow(hwnd, NativeObjectModel, ref iid, out model) == 0 && model != null) {
                        var candidate = new OfficePane(root, hwnd, kind, model);
                        if (candidate.IsSheet || candidate.Edit != null) result = candidate;
                    }
                } catch (Exception) { /* The pane does not expose an editable native document. */ }
                return result == null;
            }, IntPtr.Zero);
            return result;
        }

        public IntPtr Pane { get { return pane; } }

        public string ReplaceSelection(string text)
        {
            if (replace == null || String.IsNullOrEmpty(text) || text.Length > MaxSelectionChars ||
                !IsWindowVisible(pane) || GetAncestor(pane, 2) != root) return "stale_target";
            return replace(text);
        }

        void CaptureWord()
        {
            object doc = window.Document;
            dynamic range = window.Selection.Range;
            int start = range.Start, end = range.End;
            const int MainStory = 1;
            if (range.StoryType != MainStory || end - start > MaxSelectionChars || window.Document.ReadOnly) return;
            string before = range.Text ?? "";
            if (before.Contains("\a")) return; // Never replace a table cell boundary.
            SelectedText = before;
            Edit = "word";
            Label = "Word 正文选区 " + start + "–" + end;
            replace = delegate(string text) {
                dynamic current = window.Selection.Range;
                if (!Object.ReferenceEquals(doc, window.Document) || window.Document.ReadOnly ||
                    current.StoryType != MainStory || current.Start != start || current.End != end ||
                    (current.Text ?? "") != before) return "stale_target";
                current.Text = text;
                return current.Text == text ? null : "unverified_value";
            };
        }

        object SelectedShape()
        {
            const int ShapeSelection = 2, TextSelection = 3;
            dynamic selection = window.Selection;
            if ((selection.Type != ShapeSelection && selection.Type != TextSelection) ||
                selection.ShapeRange.Count != 1 || window.Presentation.ReadOnly != 0) return null;
            dynamic shape = selection.ShapeRange.Item(1);
            const int Group = 6; // Office.MsoShapeType.msoGroup
            const int MaxChildren = 32; // Bound cross-process COM calls per read.
            if (shape.Type == Group) {
                dynamic children = shape.GroupItems;
                int count = children.Count;
                if (count > MaxChildren) return null;
                object candidate = null;
                for (int i = 1; i <= count; i++) {
                    dynamic child = children.Item(i);
                    if (child.Type == Group) return null;
                    if (child.HasTextFrame == 0) continue;
                    if (candidate != null) return null;
                    candidate = child;
                }
                if (candidate == null) return null;
                shape = candidate;
            }
            return shape.HasTextFrame != 0 && shape.TextFrame.TextRange.Length <= MaxSelectionChars ? shape : null;
        }

        void CaptureSlide()
        {
            dynamic shape = SelectedShape();
            if (shape == null) return;
            object doc = window.Presentation;
            int slide = window.View.Slide.SlideID, id = shape.Id;
            string before = shape.TextFrame.TextRange.Text;
            Edit = "slide";
            Label = "PowerPoint 第 " + window.View.Slide.SlideIndex + " 页 · 文本框 " + id;
            replace = delegate(string text) {
                dynamic current = SelectedShape();
                if (current == null || !Object.ReferenceEquals(doc, window.Presentation) ||
                    window.View.Slide.SlideID != slide || current.Id != id ||
                    current.TextFrame.TextRange.Text != before) return "stale_target";
                current.TextFrame.TextRange.Text = text;
                return current.TextFrame.TextRange.Text == text ? null : "unverified_value";
            };
        }

        static bool Editable(dynamic cells)
        {
            return cells.Areas.Count == 1 && false.Equals(cells.MergeCells) &&
                false.Equals(cells.HasArray) && false.Equals(cells.HasFormula) &&
                !cells.Parent.Parent.ReadOnly && !cells.Parent.ProtectContents;
        }

        // Value2 returns a scalar for one cell or a 1-based COM SAFEARRAY.
        static object At(object value, int row, int col)
        {
            var array = value as Array;
            return array == null ? value : array.GetValue(row + array.GetLowerBound(0), col + array.GetLowerBound(1));
        }

        // Excel stores one value at the top-left of a merged range.
        // Treat the exact merge area as one logical cell, never a TSV grid.
        static bool ExactMerge(dynamic area, string address)
        {
            dynamic first = area.Cells[1, 1];
            return area.Areas.Count == 1 && area.Address[false, false] == address &&
                true.Equals(area.MergeCells) && first.MergeArea.Address[false, false] == address &&
                false.Equals(first.HasArray) && false.Equals(first.HasFormula) &&
                !area.Parent.Parent.ReadOnly && !area.Parent.ProtectContents;
        }

        void CaptureMerge(dynamic area)
        {
            string address = area.Address[false, false];
            if (!ExactMerge(area, address)) return;
            object before = area.Cells[1, 1].Value2;
            Edit = "cells";
            Label = "Excel 合并单元格 " + address + " · 单个值";
            replace = delegate(string text) {
                dynamic current = window.RangeSelection;
                if (!Object.ReferenceEquals(sheet, current.Parent) || !ExactMerge(current, address) ||
                    !Object.Equals(before, current.Cells[1, 1].Value2)) return "stale_target";
                if (text.IndexOfAny(new[] { '\r', '\n', '\t' }) >= 0) return "range_shape";
                dynamic first = current.Cells[1, 1];
                first.Value2 = "'" + text;
                return !first.HasFormula && Object.Equals(first.Value2, text) ? null : "unverified_value";
            };
        }

        void CaptureCells()
        {
            dynamic cells = window.RangeSelection;
            if (cells.Areas.Count != 1) return;
            if (true.Equals(cells.MergeCells)) {
                CaptureMerge(cells);
                return;
            }
            int rows = cells.Rows.Count, cols = cells.Columns.Count;
            if ((long)rows * cols > MaxCells || rows * cols <= 1 || !Editable(cells)) return;
            string address = cells.Address[false, false];
            object before = cells.Value2;
            Edit = "cells";
            Label = "Excel " + address + " · TSV " + rows + "×" + cols;
            replace = delegate(string text) {
                dynamic current = window.RangeSelection;
                if (!Object.ReferenceEquals(sheet, current.Parent) || current.Address[false, false] != address ||
                    !Editable(current)) return "stale_target";
                string[] lines = text.Replace("\r\n", "\n").Split('\n');
                if (lines.Length != rows) return "range_shape";
                object values = current.Value2;
                var data = new object[rows,cols];
                for (int i = 0; i < rows; i++) {
                    var fields = lines[i].Split('\t');
                    if (fields.Length != cols) return "range_shape";
                    for (int j = 0; j < cols; j++) {
                        if (!Object.Equals(At(before, i, j), At(values, i, j))) return "stale_target";
                        data[i,j] = "'" + fields[j];
                    }
                }
                current.Value2 = data;
                values = current.Value2;
                if (!false.Equals(current.HasFormula)) return "unverified_value";
                for (int i = 0; i < rows; i++)
                    for (int j = 0; j < cols; j++)
                        if ("'" + At(values, i, j) != (string)data[i,j]) return "unverified_value";
                return null;
            };
        }

        public string Replace(Rect box, string address, string text)
        {
            if (window == null || sheet == null || !IsWindowVisible(pane) || GetAncestor(pane, 2) != root ||
                !Object.ReferenceEquals(sheet, window.ActiveSheet)) return "stale_target";
            dynamic cell = window.RangeFromPoint((int)(box.Left + box.Width / 2), (int)(box.Top + box.Height / 2));
            if (cell == null || !Object.ReferenceEquals(sheet, cell.Parent) || cell.Count != 1 ||
                cell.Address[false, false] != address || !Editable(cell)) return "stale_target";
            // The type operation is literal text, including a leading '='.
            cell.Value2 = "'" + text;
            return !cell.HasFormula && String.Equals((string)cell.Value2, text, StringComparison.Ordinal)
                ? null : "unverified_value";
        }
    }
}
