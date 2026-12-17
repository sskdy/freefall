using System;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Markup;
using System.Runtime.InteropServices;
using System.Windows.Interop;
using System.Windows.Media;
using Microsoft.Win32;

namespace Freefall
{
    sealed partial class App
    {
        static void InstallTheme(Application app)
        {
            using (var stream = typeof(App).Assembly.GetManifestResourceStream("Theme.xaml"))
                app.Resources.MergedDictionaries.Add((ResourceDictionary)XamlReader.Load(stream));
            SetColors(false);
        }

        const int ImmersiveDarkMode = 20;
        [DllImport("dwmapi.dll")]
        static extern int DwmSetWindowAttribute(IntPtr handle, int attribute, ref int value, int size);
        static bool darkCaption;

        static void Caption(Window window)
        {
            if (window.WindowStyle == WindowStyle.None) return;
            var handle = new WindowInteropHelper(window).Handle;
            if (handle == IntPtr.Zero) return;
            int flag = darkCaption ? 1 : 0;
            // Unsupported Windows builds retain the native caption.
            DwmSetWindowAttribute(handle, ImmersiveDarkMode, ref flag, sizeof(int));
        }

        static Window Themed(Window window)
        {
            window.SourceInitialized += delegate { Caption(window); };
            return window;
        }

        static void SetColors(bool dark)
        {
            darkCaption = dark;
            foreach (Window window in Application.Current.Windows) Caption(window);
            Action<string,string,string> color = (name, light, night) => {
                var brush = (Brush)new BrushConverter().ConvertFromString(dark ? night : light);
                brush.Freeze();
                Application.Current.Resources[name] = brush;
            };
            color("Surface", "#FFFFFF", "#141A20");
            color("Page", "#F3F6F9", "#10151B");
            color("Control", "#EFF3F8", "#263139");
            color("Line", "#D8E1EB", "#39454E");
            color("Text", "#152438", "#F3F8F9");
            color("Muted", "#516178", "#ABBCC7");
            color("Accent", "#3056D9", "#8BF2CD");
            color("OnAccent", "#FFFFFF", "#0C3025");
            color("Tint", "#E9EFFF", "#1E3935");
            color("Success", "#0F885F", "#51D69D");
            color("Thinking", "#386EDD", "#94BFFF");
            color("Warning", "#934509", "#FFBF75");
            color("Danger", "#B72343", "#FF91A0");
            color("OnDanger", "#FFFFFF", "#401120");
        }

        void WatchTheme(object sender, UserPreferenceChangedEventArgs e)
        {
            if (!panel.Dispatcher.HasShutdownStarted)
                panel.Dispatcher.BeginInvoke(new Action(() => {
                    if (!closing && options.Theme == 2) ApplyColors();
                }));
        }

        void ApplyColors()
        {
            bool dark = options.Theme == 1;
            if (options.Theme == 2) {
                using (var key = Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"))
                    dark = key != null && Object.Equals(key.GetValue("AppsUseLightTheme"), 0);
            }
            SetColors(dark);
        }

        void InitModes()
        {
            var strip = Get<UniformGrid>("Modes");
            foreach (Mode target in new[] { Mode.Preview, Mode.Guide, Mode.Drive, Mode.Background, Mode.Realtime }) {
                var item = (ComboBoxItem)mode.Items[(int)target];
                var tab = new Button { Content = item.Content.ToString().Split('·')[0].Trim(), Tag = target,
                    ToolTip = item.Content, FontSize = 13, Padding = new Thickness(3,7,3,7), Margin = new Thickness(2) };
                tab.Click += delegate { if (!(target == Mode.Realtime && Realtime)) SelectedMode = target; };
                strip.Children.Add(tab);
            }
            BuildWave(Get<UniformGrid>("Wave"));
        }

        const double RestHeight = 3;
        UniformGrid liveWave;

        static void BuildWave(UniformGrid wave)
        {
            for (int i = 0; i < wave.Columns; ++i) {
                var bar = new Border { Height = RestHeight, Width = 3, CornerRadius = new CornerRadius(2), VerticalAlignment = VerticalAlignment.Center };
                bar.SetResourceReference(Border.BackgroundProperty, "Accent");
                wave.Children.Add(bar);
            }
        }

        void RefreshModes()
        {
            foreach (Button tab in Get<UniformGrid>("Modes").Children) {
                var target = (Mode)tab.Tag;
                bool selected = Realtime ? target == Mode.Realtime : target == SelectedMode;
                tab.IsEnabled = mode.IsEnabled && ((ComboBoxItem)mode.Items[(int)target]).IsEnabled;
                tab.SetResourceReference(Control.ForegroundProperty, selected ? "Accent" : "Text");
                tab.SetResourceReference(Control.BackgroundProperty, selected ? "Surface" : "Control");
                tab.FontWeight = selected ? FontWeights.SemiBold : FontWeights.Normal;
            }
            Visible("Mode", Realtime);
        }

        void ResetLevel()
        {
            Get<ProgressBar>("Volume").Value = 0;
            foreach (Border bar in Get<UniformGrid>("Wave").Children) bar.Height = RestHeight;
        }

        void ShowLevel(int value)
        {
            Get<ProgressBar>("Volume").Value = value;
            var wave = liveWave ?? Get<UniformGrid>("Wave");
            for (int i = wave.Columns - 1; i > 0; --i)
                ((Border)wave.Children[i]).Height = ((Border)wave.Children[i-1]).Height;
            ((Border)wave.Children[0]).Height = RestHeight + (wave.Height - RestHeight) * Math.Min(100, Math.Max(0, value)) / 100.0;
        }
    }
}
