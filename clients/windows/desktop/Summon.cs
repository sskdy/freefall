using System;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Threading;
using System.Runtime.InteropServices;
using System.Text;
using Map = System.Collections.Generic.Dictionary<string, object>;

namespace Freefall
{
    sealed partial class App
    {
        [DllImport("user32.dll", CharSet=CharSet.Unicode)]
        static extern int GetWindowText(IntPtr hwnd, StringBuilder text, int length);
        AutomationBridge origin;
        IntPtr originalWindow;
        string originalTitle;
        bool summoning, inserting;
        readonly DispatcherTimer forget = new DispatcherTimer { Interval = TimeSpan.FromMinutes(5) };

        void InitOrigin()
        {
            forget.Tick += delegate { ForgetOrigin(); };
            Btn("ForgetOrigin").Click += delegate { ForgetOrigin(); };
            Btn("DraftSelection").Click += delegate { UseOrigin(null); };
            Btn("InsertInput").Click += delegate { UseOrigin(input.Text); };
            Btn("InsertReply").Click += delegate { UseOrigin(Get<TextBox>("ReplyText").Text); };
        }

        static string TitleOf(IntPtr hwnd)
        {
            var text = new StringBuilder(512);
            GetWindowText(hwnd, text, text.Capacity);
            return text.ToString();
        }

        void ForgetOrigin()
        {
            forget.Stop();
            if (origin != null) origin.Dispose();
            origin = null;
            originalTitle = null;
            Visible("Original", false);
            Get<TextBlock>("Origin").Text = "";
        }

        async void Summon()
        {
            if (summoning || inserting) return;
            if (options.ExcludedApps != "" || !options.Remember || worker != null || !ready || speech.Active) { ShowPanel(); return; }
            ForgetOrigin();
            var window = GetForegroundWindow();
            summoning = true;
            try {
                var id = Automation.Identity(window);
                if (id == null) return;
                originalWindow = window;
                originalTitle = TitleOf(window);
                origin = new AutomationBridge(null, id, true);
                var result = await origin.Request(new Map { { "op", "remember" } });
                if (closing || worker != null || origin == null || GetForegroundWindow() != window ||
                    originalTitle != TitleOf(window) || !result.ContainsKey("length")) { ForgetOrigin(); return; }
                int count = (int)result["length"];
                Get<TextBlock>("Origin").Text = (count == 0 ? "原光标" : "原选区 · " + count + " 字符") + "  ·  " + originalTitle;
                Btn("DraftSelection").IsEnabled = count > 0;
                Visible("Original", true);
                forget.Start();
            } catch (Exception) { ForgetOrigin(); }
            finally {
                summoning = false;
                if (!closing && worker == null) {
                    ShowPanel();
                    if (origin == null) Status("未能核实原输入框，已跳过选区");
                }
            }
        }

        async void UseOrigin(string value)
        {
            var current = origin;
            if (!options.AllowDrive || current == null || worker != null || inserting || speech.Active) return;
            inserting = true;
            try {
                if (TitleOf(originalWindow) != originalTitle) throw new InvalidOperationException();
                if (value == null) {
                    var result = await current.Request(new Map { { "op", "selection" } });
                    if (origin != current || worker != null || closing) return;
                    string draft = (string)((ComboBoxItem)Box("SelectionAction").SelectedItem).Tag + "\n" + result["text"];
                    if (draft.Length > input.MaxLength) { Status("选区过长，请缩小后重试"); return; }
                    if (input.Text.Length > 0 && MessageBox.Show(panel, "替换当前任务草稿？", "Freefall",
                        MessageBoxButton.OKCancel, MessageBoxImage.Question, MessageBoxResult.Cancel) != MessageBoxResult.OK) return;
                    SelectedMode = Mode.Guide;
                    input.Text = draft;
                    input.Focus();
                    Status("原选区已填入，尚未发送。请核对模型和共享范围。");
                    return;
                }
                if (String.IsNullOrEmpty(value) || value.Length > input.MaxLength) { Status("写回内容为空或过长"); return; }
                var preview = new Window { Owner = panel, Title = "核对写回内容", Width = 460, Height = 360,
                    WindowStartupLocation = WindowStartupLocation.CenterOwner, ShowInTaskbar = false };
                Themed(preview);
                preview.SetResourceReference(Window.BackgroundProperty, "Page");
                preview.SetResourceReference(Window.ForegroundProperty, "Text");
                var content = new DockPanel { Margin = new Thickness(16) };
                var confirm = new Button { Content = "确认写回原位置", Padding = new Thickness(10), Margin = new Thickness(0,8,0,0) };
                confirm.Click += delegate { preview.DialogResult = true; };
                var title = new TextBlock { Text = Get<TextBlock>("Origin").Text, TextWrapping = TextWrapping.Wrap, MaxHeight = 75 };
                DockPanel.SetDock(title, Dock.Top);
                DockPanel.SetDock(confirm, Dock.Bottom);
                content.Children.Add(title);
                content.Children.Add(confirm);
                content.Children.Add(new TextBox { IsReadOnly = true, TextWrapping = TextWrapping.Wrap, Text = value,
                    VerticalScrollBarVisibility = ScrollBarVisibility.Auto });
                preview.Content = content;
                SetWindowDisplayAffinity(new System.Windows.Interop.WindowInteropHelper(preview).EnsureHandle(), Buddy.ExcludeFromCapture);
                if (preview.ShowDialog() != true) return;
                if (origin != current || TitleOf(originalWindow) != originalTitle) throw new InvalidOperationException();
                var write = await current.Request(new Map { { "op", "insert" }, { "text", value } });
                if (!write.ContainsKey("verified") || !(bool)write["verified"]) throw new InvalidOperationException();
                ForgetOrigin();
                Status("已写回并核对原位置");
            } catch (Exception) {
                ForgetOrigin();
                Status("目标已变化或无法核验，请检查原窗口。不会自动重试。");
            } finally { inserting = false; }
        }
    }
}
