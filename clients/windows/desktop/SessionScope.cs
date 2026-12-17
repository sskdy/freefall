using System;
using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Media.Imaging;
using System.Diagnostics;

namespace Freefall
{
    sealed partial class App
    {
        readonly Recovery carry = new Recovery();
        readonly Stopwatch carryAge = new Stopwatch();
        bool ReadOnlyScope { get { return !Drive && !Background && !LocalOnly; } }
        bool CanvasScope { get { return ReadOnlyScope && Private && Get<CheckBox>("CanvasScope").IsChecked == true; } }
        bool MaskScreen { get { return !Private && ReadOnlyScope && options.ExcludedApps != "" &&
            !options.RequireWindow && Get<CheckBox>("MaskScreen").IsChecked == true; } }
        int ScreenIndex { get { return Private ? 0 : Math.Max(0, Get<ComboBox>("ScreenIndex").SelectedIndex); } }

        void InitScope()
        {
            var screens = Get<ComboBox>("ScreenIndex");
            screens.Items.Add("鼠标所在屏幕");
            for (int n = 1; n <= System.Windows.Forms.Screen.AllScreens.Length; n++)
                screens.Items.Add("显示器 " + n);
            screens.SelectedIndex = 0;
            screens.SelectionChanged += delegate { ForgetTurns(); Refresh(); };
            foreach (var name in new[] { "CanvasScope", "MaskScreen" }) {
                var toggle = Get<CheckBox>(name);
                toggle.Checked += delegate { ForgetTurns(); Refresh(); };
                toggle.Unchecked += delegate { ForgetTurns(); Refresh(); };
            }
            Btn("PreviewScope").Click += delegate { PreviewScope(); };
        }

        void RememberTurn(bool user, string text)
        {
            if (!Memory || LocalOnly || writing || String.IsNullOrWhiteSpace(text)) return;
            if (carryAge.Elapsed >= TimeSpan.FromMinutes(30)) carry.Dialogue.Clear();
            carry.Remember(user, text);
            carryAge.Restart();
        }

        object[] Transfer()
        {
            bool selected = Get<CheckBox>("Transfer").IsChecked == true;
            Get<CheckBox>("Transfer").IsChecked = false;
            if (!selected || !Memory || LocalOnly || carryAge.Elapsed >= TimeSpan.FromMinutes(30))
                return new object[0];
            return carry.Dialogue.ToArray();
        }

        void RefreshScope(bool editable)
        {
            bool single = options.RequireWindow || options.ExcludedApps != "";
            Visible("ScreenIndex", !Private);
            Visible("CanvasScope", Private && ReadOnlyScope && !single);
            Visible("MaskScreen", !Private && ReadOnlyScope && !options.RequireWindow && options.ExcludedApps != "");
            Visible("Transfer", Memory && !LocalOnly && carry.Dialogue.Count > 0 &&
                carryAge.Elapsed < TimeSpan.FromMinutes(30));
            Btn("PreviewScope").IsEnabled = editable && !listing && worker == null &&
                (!Private ? !single || MaskScreen : windows.SelectedItem != null);
        }

        void PreviewScope()
        {
            var selected = SelectedWindows();
            if (Private && selected.Length == 0) return;
            var target = new { preview_scope = true, canvas = CanvasScope, mask = MaskScreen,
                policy = Privacy(), screen_index = ScreenIndex, window = Private ? selected[0].Tag : null };
            var label = new TextBlock { Text = "正在本机预览…", Margin = new Thickness(14), TextWrapping = TextWrapping.Wrap };
            var image = new Image { Margin = new Thickness(12) };
            var body = new DockPanel();
            DockPanel.SetDock(label, Dock.Top);
            body.Children.Add(label);
            body.Children.Add(image);
            var dialog = Themed(new Window { Title = "共享范围 · 本机快照", Owner = panel,
                Width = 720, Height = 480, WindowStartupLocation = WindowStartupLocation.CenterOwner, Content = body });
            dialog.SetResourceReference(Window.BackgroundProperty, "Page");
            dialog.SetResourceReference(Window.ForegroundProperty, "Text");
            SetWindowDisplayAffinity(new WindowInteropHelper(dialog).EnsureHandle(), Buddy.ExcludeFromCapture);
            using (var child = new Worker()) {
                dialog.Closed += delegate { child.AbortProbe(); };
                dialog.Loaded += async delegate {
                    try {
                        await child.Submit(target);
                        await child.Read(msg => {
                            if (!msg.ContainsKey("jpeg")) { label.Text = (string)msg["text"]; return; }
                            var bytes = Convert.FromBase64String((string)msg["jpeg"]);
                            var picture = new BitmapImage();
                            using (var stream = new MemoryStream(bytes)) {
                                picture.BeginInit();
                                picture.CacheOption = BitmapCacheOption.OnLoad;
                                picture.StreamSource = stream;
                                picture.EndInit();
                            }
                            image.Source = picture;
                            label.Text = "仅本机预览，未上传。多窗口协作仅预览主窗口。窗口变化会影响实际共享内容。";
                        });
                    } catch (Exception ex) { label.Text = ex.Message; }
                };
                dialog.ShowDialog();
            }
        }
    }
}
