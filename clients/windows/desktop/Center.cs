using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Linq;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Media;

namespace Freefall
{
    public sealed class PlannerProfile
    {
        public string Name { get; set; }
        public string Provider, Endpoint;
        public bool Saved;
    }

    sealed partial class App
    {
        string endpoint = "", projectModel;
        readonly Queue<string> connectionLog = new Queue<string>();
        Window sharing;
        Button sharingStop;
        string sharingScope;
        bool Remote { get { return !smoke && !String.IsNullOrWhiteSpace(options.BrainUrl); } }
        object Privacy()
        {
            return new { foreground = true, drive = options.AllowDrive, voice = options.LocalVoice, window = options.RequireWindow,
                strict = options.Strict, excluded = options.ExcludedApps.Split('\n').Select(x => x.Trim()).Where(x => x != "").ToArray() };
        }

        void LogBrain(string state)
        {
            if (connectionLog.Count >= 100) connectionLog.Dequeue();
            connectionLog.Enqueue(DateTime.Now.ToString("T") + "  " + state);
            if (settings != null) Pref<TextBox>("BrainLog").Text = String.Join(Environment.NewLine, connectionLog);
        }

        async void CheckService(bool accounts)
        {
            var owner = settings;
            var button = ButtonFor(accounts ? "Detect" : "Reconnect");
            var output = Pref<TextBlock>(accounts ? "Accounts" : "BrainState");
            string url = Pref<TextBox>("BrainUrl").Text.Trim();
            button.IsEnabled = false;
            output.Text = "正在检测…";
            try {
                bool embedded = !accounts && url.Length == 0;
                using (var child = new Worker(embedded ? Worker.Request.Models : Worker.Request.Session)) {
                    if (!embedded) await child.Submit(accounts ? (object)new { accounts = true } : new { probe_brain = url });
                    int code = await child.Read(msg => {
                        if (owner == settings) output.Text = embedded ? "本机进程已就绪" : (string)msg["text"];
                    });
                    if (!accounts && owner == settings) LogBrain(code == 0 ? "握手成功" : "连接失败");
                }
            } catch (Exception ex) {
                output.Text = ex.Message;
                if (!accounts && owner == settings) LogBrain("连接失败");
            } finally { button.IsEnabled = true; }
        }

        static string Address(string text, string secure, string plain)
        {
            string value = text.Trim();
            if (value == "") return "";
            Uri uri;
            if (!Uri.TryCreate(value, UriKind.Absolute, out uri) || uri.Host == "" || uri.UserInfo != "" ||
                uri.Query != "" || uri.Fragment != "" || value.Contains("\\") ||
                !(uri.Scheme == secure || uri.Scheme == plain && uri.IsLoopback))
                throw new ArgumentException("地址无效，明文仅允许本机，不能含账号、查询或片段");
            return value;
        }

        PlannerProfile Draft()
        {
            string url = Address(Pref<TextBox>("Endpoint").Text, "https", "http");
            string model = Pref<ComboBox>("Planner").Text.Trim();
            if (url != "" && !model.StartsWith("openai-compatible:", StringComparison.Ordinal))
                throw new ArgumentException("自定义地址请使用 openai-compatible:模型名");
            return new PlannerProfile { Name = Pref<TextBox>("ProfileName").Text.Trim(), Provider = model,
                Endpoint = url, Saved = Checked("UseVault") };
        }

        ObservableCollection<PlannerProfile> InitCenter(ComboBox planner)
        {
            var profiles = new ObservableCollection<PlannerProfile>(options.Profiles);
            var list = Pref<ComboBox>("Profiles");
            var key = Pref<PasswordBox>("ProfileKey");
            var url = Pref<TextBox>("Endpoint");
            var name = Pref<TextBox>("ProfileName");
            var vault = Pref<CheckBox>("UseVault");
            var brain = Pref<TextBox>("BrainUrl");
            brain.Text = options.BrainUrl;
            Pref<TextBlock>("BrainState").Text = Remote ? "独立服务 · 按任务连接" : "自动启动本机进程";
            Pref<TextBox>("BrainLog").Text = String.Join(Environment.NewLine, connectionLog);
            Pref<CheckBox>("AllowDrive").IsChecked = options.AllowDrive;
            Pref<ComboBox>("ExecutionMode").SelectedValue = options.ExecutionMode;
            Pref<CheckBox>("LocalVoice").IsChecked = options.LocalVoice;
            Pref<CheckBox>("RequireWindow").IsChecked = options.RequireWindow;
            Pref<TextBox>("ExcludedApps").Text = options.ExcludedApps;
            url.Text = endpoint;
            vault.IsChecked = Get<CheckBox>("Saved").IsChecked;
            key.Password = secret.Password;
            list.ItemsSource = profiles;
            TextChangedEventHandler invalidate = delegate { key.Clear(); vault.IsChecked = false; };
            url.TextChanged += invalidate;
            planner.AddHandler(TextBox.TextChangedEvent, invalidate);
            Action<PlannerProfile> pick = p => {
                key.Clear();
                name.Text = p.Name;
                planner.Text = p.Provider;
                url.Text = p.Endpoint;
                vault.IsChecked = p.Saved;
            };
            list.SelectionChanged += delegate {
                if (list.SelectedItem != null) pick((PlannerProfile)list.SelectedItem);
            };
            ButtonFor("StoreProfile").Click += delegate {
                try {
                    var p = Draft();
                    if (p.Name == "" || p.Provider == "") throw new ArgumentException("请输入名称和模型");
                    var old = profiles.FirstOrDefault(x => x.Name == p.Name);
                    if (old != null) profiles.Remove(old);
                    profiles.Add(p);
                    Notice("应用后保存档案，密钥需在主面板单独保存。");
                } catch (Exception ex) { Notice(ex.Message); }
            };
            ButtonFor("DropProfile").Click += delegate {
                profiles.Remove((PlannerProfile)list.SelectedItem);
                list.SelectedIndex = -1;
                Notice("应用后删除档案，Windows 凭据可在主面板单独删除。");
            };
            ButtonFor("ResetProfile").Click += delegate { list.SelectedIndex = -1; pick(new PlannerProfile { Provider = projectModel }); };
            ButtonFor("ChatGPT").Click += delegate { list.SelectedIndex = -1; pick(new PlannerProfile { Provider = "chatgpt:" }); };
            ButtonFor("Detect").Click += delegate { CheckService(true); };
            ButtonFor("Reconnect").Click += delegate { CheckService(false); };
            if (!smoke) CheckService(true);
            return profiles;
        }

        void ShowSharing(string scope)
        {
            sharingScope = scope;
            var stop = sharingStop = new Button { Content = SharingLabel(), Padding = new Thickness(14, 6, 14, 6),
                FontWeight = FontWeights.SemiBold };
            stop.SetResourceReference(Control.BackgroundProperty, "Danger");
            stop.SetResourceReference(Control.ForegroundProperty, "OnDanger");
            stop.Click += delegate { Stop(); };
            var row = new StackPanel { Orientation = Orientation.Horizontal };
            if (Realtime) {
                liveWave = new System.Windows.Controls.Primitives.UniformGrid { Columns = 16, Width = 85, Height = 25, Margin = new Thickness(6,0,12,0) };
                BuildWave(liveWave);
                row.Children.Add(liveWave);
            }
            row.Children.Add(stop);
            var card = new Border { CornerRadius = new CornerRadius(14), Padding = new Thickness(5), Child = row, BorderThickness = new Thickness(1) };
            card.SetResourceReference(Border.BackgroundProperty, "Surface");
            card.SetResourceReference(Border.BorderBrushProperty, "Line");
            sharing = new Window { AllowsTransparency = true, Background = Brushes.Transparent, WindowStyle = WindowStyle.None, ShowActivated = false, ShowInTaskbar = false,
                Topmost = true, ResizeMode = ResizeMode.NoResize, SizeToContent = SizeToContent.WidthAndHeight,
                Left = SystemParameters.WorkArea.Left + 12, Top = SystemParameters.WorkArea.Top + 12, Content = card };
            sharing.Closed += delegate { liveWave = null; };
            CaptureProtection.Register(sharing);
            sharing.Closing += delegate { if (sharing != null) Stop(); };
            sharing.Show();
        }
    }
}
