using System;
using System.Collections;
using System.Linq;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Threading;
using Microsoft.Win32;
using Map = System.Collections.Generic.Dictionary<string, object>;

namespace Freefall
{
    sealed partial class App
    {
        Window settings;
        T Pref<T>(string id) where T : class { return (T)settings.FindName(id); }
        Button ButtonFor(string id) { return Pref<Button>(id); }
        bool Checked(string id) { return Pref<CheckBox>(id).IsChecked == true; }
        void Notice(string text) { Pref<TextBlock>("Notice").Text = text; }
        readonly DispatcherTimer follow = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(80) };

        void ApplyAppearance()
        {
            CaptureProtection.Configure(options.ProtectCapture);
            buddy.Configure(options);
            ink.Configure(options);
            if (!options.Remember) ForgetOrigin();
            if (options.Buddy && options.Follow) follow.Start(); else follow.Stop();
            ApplyColors();
        }

        void FollowPointer(object sender, EventArgs args)
        {
            if (panel.IsVisible || worker != null || closing || summoning) return;
            var at = System.Windows.Forms.Cursor.Position;
            var point = new Point(at.X + 24, at.Y + 24);
            if (!buddy.Visible) buddy.Show(point, "Freefall");
            else buddy.Fly(point);
        }

        // Registered combinations may arrive as WM_HOTKEY instead of KeyDown.
        bool RecordExisting(ShortcutAction action)
        {
            var field = Keyboard.FocusedElement as TextBox;
            var record = field == null ? null : field.Tag as Action<Shortcut>;
            if (record == null || !settings.IsActive) return false;
            record(options.Keys[(int)action]);
            return true;
        }

        void ShowSettings(int tab = 0)
        {
            if (!ready || worker != null || speech.Active || settings != null || libraryOpen || saving) return;
            var voice = Get<Expander>("VoiceSettings");
            var parent = (Panel)voice.Parent;
            int index = parent.Children.IndexOf(voice);
            bool expanded = voice.IsExpanded, storage = false, setup = false;
            try {
                settings = Load("Settings.xaml");
                settings.Owner = setupDialog ?? panel;
                ButtonFor("Setup").IsEnabled = !setupOpen;
                settings.MaxHeight = SystemParameters.WorkArea.Height;
                CaptureProtection.Register(settings);
                Pref<CheckBox>("Startup").IsChecked = DesktopOptions.Startup;
                Pref<TextBlock>("CurrentVersion").Text = "Freefall Windows  " + Updates.Version;
                Pref<CheckBox>("AutoUpdate").IsChecked = options.AutoUpdate;
                ButtonFor("CheckUpdates").Click += delegate { CheckUpdates(false); };
                Pref<CheckBox>("Tray").IsChecked = options.Tray;
                Pref<CheckBox>("Single").IsChecked = options.Single;
                Pref<CheckBox>("Buddy").IsChecked = options.Buddy;
                Pref<CheckBox>("Follow").IsChecked = options.Follow;
                Pref<CheckBox>("Draw").IsChecked = options.Draw;
                Pref<CheckBox>("ProtectCapture").IsChecked = options.ProtectCapture;
                Pref<CheckBox>("Exclude").IsChecked = options.Exclude;
                Pref<CheckBox>("ExcludeInk").IsChecked = options.ExcludeInk ?? options.Exclude;
                Pref<CheckBox>("Remember").IsChecked = options.Remember;
                Pref<Slider>("Speed").Value = options.Speed;
                Pref<Slider>("Tolerance").Value = options.Tolerance;
                Pref<ComboBox>("Theme").SelectedIndex = options.Theme;
                var planner = Pref<ComboBox>("Planner");
                planner.ItemsSource = models.Items.Cast<string>().ToArray();
                planner.Text = models.Text;
                var profiles = InitCenter(planner);
                Pref<TextBox>("Decision").Text = Field("DecisionProvider");
                Pref<TextBox>("Live").Text = Field("LiveModel");
                var keys = options.Keys.ToArray();
                var fields = Pref<StackPanel>("KeyFields");
                foreach (string label in new[] { "打开或收起面板", "按住说话", "停止任务" }) {
                    int i = fields.Children.Count / 2;
                    var box = new TextBox { IsReadOnly = true, Text = keys[i].ToString() };
                    fields.Children.Add(new TextBlock { Text = label });
                    fields.Children.Add(box);
                    Action<Shortcut> record = shortcut => {
                        keys[i] = shortcut;
                        box.Text = shortcut.ToString();
                        Notice("保存后生效");
                    };
                    box.Tag = record;
                    box.PreviewKeyDown += (s, e) => {
                        if (e.Key == Key.Tab || e.Key == Key.Escape) return;
                        e.Handled = true;
                        var k = e.Key == Key.System ? e.SystemKey : e.Key;
                        if (!Shortcut.Valid(k, Keyboard.Modifiers)) { Notice("请加入 Ctrl、Alt 或 Win"); return; }
                        record(new Shortcut { Key = k, Mods = Keyboard.Modifiers });
                    };
                }
                ButtonFor("Defaults").Click += delegate {
                    keys = new DesktopOptions().Keys;
                    for (int i = 0; i < keys.Length; i++) ((TextBox)fields.Children[2*i+1]).Text = keys[i].ToString();
                };
                ButtonFor("Setup").Click += delegate { setup = true; settings.Close(); };
                ButtonFor("Storage").Click += delegate { storage = true; settings.Close(); };
                ButtonFor("Ping").Click += async delegate {
                    var owner = settings;
                    ButtonFor("Ping").IsEnabled = false;
                    if (planner.Text.Trim() == demo) {
                        Notice("当前是离线演示，请先选择要测试的规划模型。");
                        ButtonFor("Ping").IsEnabled = true;
                        return;
                    }
                    Notice("正在测试连接…");
                    try {
                        using (var child = new Worker()) {
                            var draft = Draft();
                            await child.Submit(new { ping = draft.Provider, endpoint = draft.Endpoint,
                                key = Pref<PasswordBox>("ProfileKey").Password, saved = draft.Saved });
                            await child.Read(msg => { if (owner == settings) Notice((string)msg["text"]); });
                        }
                    } catch (Exception ex) { if (owner == settings) Notice(ex.Message); }
                    finally { if (owner == settings) ButtonFor("Ping").IsEnabled = true; }
                };
                ButtonFor("Apply").Click += delegate {
                    try {
                        string spec = planner.Text.Trim();
                        if (spec.Length == 0 || spec.Length > 160) throw new ArgumentException("请选择规划模型");
                        var draft = Draft();
                        Bind(new DesktopOptions {
                            AutoUpdate = Checked("AutoUpdate"),
                            BrainUrl = Address(Pref<TextBox>("BrainUrl").Text, "wss", "ws"), Profiles = profiles.ToArray(),
                            AllowDrive = Checked("AllowDrive"), ExecutionMode = (string)Pref<ComboBox>("ExecutionMode").SelectedValue,
                            RequireWindow = Checked("RequireWindow"),
                            LocalVoice = Checked("LocalVoice"), ExcludedApps = Pref<TextBox>("ExcludedApps").Text.Trim(),
                            Keys = keys, Tray = Checked("Tray"), Single = Checked("Single"),
                            Theme = Pref<ComboBox>("Theme").SelectedIndex, Tolerance = (int)Pref<Slider>("Tolerance").Value,
                            Buddy = Checked("Buddy"), Follow = Checked("Follow"), Draw = Checked("Draw"),
                            ProtectCapture = Checked("ProtectCapture"), Remember = Checked("Remember"), Exclude = Checked("Exclude"), ExcludeInk = Checked("ExcludeInk"), Speed = Pref<Slider>("Speed").Value
                        }, Checked("Startup"));
                        ApplyAppearance();
                        if (spec != models.Text) models.Text = spec;
                        if (endpoint != draft.Endpoint || Remote) ForgetTurns();
                        endpoint = draft.Endpoint;
                        secret.Password = Pref<PasswordBox>("ProfileKey").Password;
                        Get<CheckBox>("Saved").IsChecked = draft.Saved;
                        if (!options.AllowDrive || options.ExcludedApps != "") ForgetOrigin();
                        if (options.LocalVoice) Silence();
                        if ((Remote && SelectedMode == Mode.Workspace) || (!options.AllowDrive && (Drive || Background)))
                            SelectedMode = Mode.Preview;
                        if (Remote) Get<CheckBox>("LocalOnly").IsChecked = false;
                        Get<CheckBox>("AppScope").IsChecked = false;
                        Get<CheckBox>("CanvasScope").IsChecked = false;
                        Get<CheckBox>("MaskScreen").IsChecked = false;
                        ResetAuthorization();
                        if (options.RequireWindow || options.ExcludedApps != "") shareOne.IsChecked = true;
                        Refresh();
                        Get<TextBox>("DecisionProvider").Text = Pref<TextBox>("Decision").Text.Trim();
                        Get<TextBox>("LiveModel").Text = Pref<TextBox>("Live").Text.Trim();
                        settings.Close();
                    } catch (Exception ex) { Notice(ex.Message); }
                };
                InitModelManager();
                Pref<TabControl>("Tabs").SelectedIndex = tab;
                parent.Children.Remove(voice);
                Pref<ContentControl>("VoiceHost").Content = voice;
                voice.IsExpanded = true;
                if (smoke) {
                    settings.Loaded += async delegate {
                        var execution = Pref<ComboBox>("ExecutionMode");
                        if ((string)execution.SelectedValue != options.ExecutionMode || execution.Items.Count != 3)
                            throw new InvalidOperationException("Unexpected execution preference");
                        foreach (ComboBoxItem item in execution.Items) {
                            execution.SelectedItem = item;
                            new DesktopOptions { ExecutionMode = (string)execution.SelectedValue }.Validate();
                        }
                        execution.SelectedValue = options.ExecutionMode;
                        var address = Pref<TextBox>("Endpoint");
                        var password = Pref<PasswordBox>("ProfileKey");
                        planner.Text = "openai-compatible:smoke";
                        address.Text = "https://example.org/v1";
                        password.Password = "temporary";
                        Pref<CheckBox>("UseVault").IsChecked = true;
                        address.Text = "https://example.net/v1";
                        if (password.Password.Length != 0 || Draft().Saved || Draft().Endpoint != address.Text)
                            throw new InvalidOperationException("Profile credential scope failed");
                        if (Checked("ProtectCapture") != options.ProtectCapture)
                            throw new InvalidOperationException("Missing capture preference");
                        var protect = Pref<CheckBox>("ProtectCapture");
                        try {
                            foreach (bool enabled in new[] { false, true }) {
                                protect.IsChecked = enabled;
                                if (Pref<CheckBox>("Exclude").IsEnabled != enabled ||
                                    Pref<CheckBox>("ExcludeInk").IsEnabled != enabled)
                                    throw new InvalidOperationException("Capture controls out of sync");
                                CaptureProtection.Configure(enabled);
                                ShowSharing("测试");
                                uint actual;
                                foreach (var window in new[] { settings, sharing })
                                    if (!GetWindowDisplayAffinity(new WindowInteropHelper(window).Handle, out actual) ||
                                        actual != (enabled ? 0x11u : 0u))
                                        throw new InvalidOperationException("Capture state mismatch");
                                var indicator = sharing;
                                sharing = null;
                                indicator.Close();
                            }
                        } finally {
                            protect.IsChecked = options.ProtectCapture;
                            CaptureProtection.Configure(options.ProtectCapture);
                        }
                        Box("SpeechEngine").SelectedIndex = 2;
                        ConfigureInput();
                        if (speech.InputEngine != "local") throw new InvalidOperationException("Local engine was not selected");
                        Box("SpeechEngine").SelectedIndex = 0;
                        await Manage("catalog");
                        settings.Close();
                    };
                }
                settings.ShowDialog();
                if (smoke && Pref<ListBox>("SpeechModels").Items.Count == 0)
                    throw new InvalidOperationException(Pref<TextBlock>("Job").Text);
            } catch (Exception ex) { if (smoke) throw; Status(ex.Message); }
            finally {
                if (voice.Parent != parent) {
                    Pref<ContentControl>("VoiceHost").Content = null;
                    parent.Children.Insert(index, voice);
                }
                voice.IsExpanded = expanded;
                settings = null;
                Refresh();
            }
            if (setup && !setupOpen) ShowSetup();
            if (storage) Btn("Library").RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        }

        Worker modelJob;
        bool runtimeReady;
        string Spec { get {
            var item = Pref<ListBox>("SpeechModels").SelectedItem as ListBoxItem;
            return item == null ? "" : (string)((Map)item.Tag)["spec"];
        } }

        void ModelButtons()
        {
            bool idle = modelJob == null;
            var item = Pref<ListBox>("SpeechModels").SelectedItem as ListBoxItem;
            var model = item == null ? null : (Map)item.Tag;
            bool installed = model != null && (bool)model["installed"];
            ButtonFor("Install").IsEnabled = idle && model != null;
            ButtonFor("Use").IsEnabled = idle && installed && runtimeReady;
            ButtonFor("Verify").IsEnabled = idle && installed;
            ButtonFor("Remove").IsEnabled = idle && model != null && (bool)model["partial"];
            ButtonFor("Reload").IsEnabled = ButtonFor("Apply").IsEnabled = idle;
            Pref<ListBox>("SpeechModels").IsEnabled = idle;
        }

        void UseModel(string spec)
        {
            try {
                int index = spec.Length > 0 ? 2 : 0;
                using (var key = Registry.CurrentUser.CreateSubKey(VoicePath)) {
                    key.SetValue("LocalModel", spec);
                    key.SetValue("SpeechEngine", index);
                }
                SetLocalModel(spec);
                Box("SpeechEngine").SelectedIndex = index;
                Notice("已保存听写引擎 · " + (index == 0 ? "Windows" : spec));
            } catch (Exception ex) { Notice(ex.Message); }
        }

        void InitModelManager()
        {
            var list = Pref<ListBox>("SpeechModels");
            list.SelectionChanged += delegate { ModelButtons(); };
            ButtonFor("Use").Click += delegate { UseModel(Spec); };
            ButtonFor("Fallback").Click += delegate { UseModel(""); };
            ButtonFor("CancelJob").Click += delegate { CancelModel(); };
            foreach (string id in new[] { "Install", "Verify", "Remove", "Reload" })
                ButtonFor(id).Click += async delegate {
                    if (id == "Remove" && MessageBox.Show(settings, "移除 " + Spec + " 的本地模型文件？",
                        "Freefall", MessageBoxButton.OKCancel, MessageBoxImage.Warning, MessageBoxResult.Cancel) != MessageBoxResult.OK) return;
                    await Manage(id == "Reload" ? "catalog" : id.ToLowerInvariant());
                };
            settings.Closing += (s,e) => {
                if (modelJob != null) { e.Cancel = true; storageClosePending = true; CancelModel(); }
            };
            Pref<TabControl>("Tabs").SelectionChanged += async (s,e) => {
                if (e.Source == s && Pref<TabItem>("LocalTab").IsSelected && list.Items.Count == 0 && modelJob == null) await Manage("catalog");
            };
            ModelButtons();
        }

        bool storageClosePending;
        void CancelModel()
        {
            if (modelJob == null) return;
            ButtonFor("CancelJob").IsEnabled = false;
            Pref<TextBlock>("Job").Text = "正在取消，等待当前网络读取结束…";
            modelJob.Send(new { cancel = true });
        }

        async Task Manage(string action)
        {
            if (modelJob != null) return;
            string spec = Spec;
            var progress = Pref<ProgressBar>("Progress");
            var status = Pref<TextBlock>("Job");
            progress.Value = 0;
            status.Text = "处理中…";
            try {
                using (modelJob = new Worker()) {
                    ModelButtons();
                    ButtonFor("CancelJob").IsEnabled = action == "install" || action == "verify";
                    await modelJob.Submit(new { voice = action, model = spec });
                    int code = await modelJob.Read(msg => {
                        switch ((string)msg["type"]) {
                            case "progress": progress.Value = (int)msg["percent"]; break;
                            case "error": throw new InvalidOperationException((string)msg["text"]);
                            case "catalog":
                                runtimeReady = (bool)msg["ready"];
                                var providers = ((IEnumerable)msg["providers"]).Cast<string>().ToArray();
                                string adapters = String.Join(", ", ((IEnumerable)msg["adapters"]).Cast<string>());
                                Pref<TextBlock>("Hardware").Text = (runtimeReady ?
                                    "本机 CPU · " + msg["cpu"] + " 逻辑核心 · 可用后端 " + String.Join(", ", providers) :
                                    "缺少 ONNX 运行环境，请安装项目的 local-stt 依赖或切回 Windows 听写。") +
                                    (adapters.Length == 0 ? "" : "\n显示适配器 · " + adapters) + "\n" + msg["path"];
                                var list = Pref<ListBox>("SpeechModels");
                                list.Items.Clear();
                                foreach (Map row in (IEnumerable)msg["models"]) {
                                    var item = new ListBoxItem { Tag = row, Padding = new Thickness(5),
                                        Content = String.Format("{0}   ·   {1:N0} MB   ·   {2}   {3}", row["spec"],
                                            Convert.ToDouble(row["size"]) / 1e6, (bool)row["installed"] ? "已安装" :
                                            (bool)row["partial"] ? "不完整" : "未安装", row["languages"]) };
                                    list.Items.Add(item);
                                    if ((string)row["spec"] == (spec.Length == 0 ? localModel : spec)) list.SelectedItem = item;
                                }
                                if (list.SelectedIndex < 0) list.SelectedIndex = 0;
                                break;
                        }
                    });
                    if (code == 0 && action == "remove" && spec == localModel) UseModel("");
                    status.Text = code != 0 ? "已取消或中断，可刷新查看" : action == "catalog" ? "选择模型以管理" :
                        action == "remove" ? "已移除" : "SHA-256 校验通过";
                }
            } catch (Exception ex) { status.Text = ex.Message; }
            finally {
                modelJob = null;
                ButtonFor("CancelJob").IsEnabled = false;
                ModelButtons();
                if (storageClosePending) { storageClosePending = false; settings.Close(); }
            }
        }
    }
}
