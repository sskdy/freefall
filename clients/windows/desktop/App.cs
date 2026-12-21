using System;
using System.Collections;
using System.Collections.Generic;
using System.Linq;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Markup;
using System.Windows.Threading;
using System.Speech.Synthesis;
using System.Threading.Tasks;
using Forms = System.Windows.Forms;

namespace Freefall
{
    sealed partial class App
    {
        [DllImport("user32.dll")] static extern bool RegisterHotKey(IntPtr hwnd, int id, uint modifiers, uint key);
        [DllImport("user32.dll")] static extern bool UnregisterHotKey(IntPtr hwnd, int id);
        [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr hwnd);
        [DllImport("user32.dll")] static extern short GetAsyncKeyState(int key);
        const int HotKey = 0x312;

        readonly Window panel = Load("Panel.xaml");
        readonly Buddy buddy = new Buddy();
        readonly Ink ink = new Ink();
        readonly Dictation speech = new Dictation();
        readonly DispatcherTimer release = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(35) };
        SpeechSynthesizer speaker;
        int spokenChars;
        const int ReplyBudget = 4000;
        readonly Forms.NotifyIcon tray = new Forms.NotifyIcon();
        readonly Queue<string> actions = new Queue<string>();
        readonly bool smoke;
        readonly IntPtr handle;
        readonly TextBox input;
        readonly ComboBox models, mode, recent, windows;
        readonly ListBox partners;
        int windowLimit, activeWindow;
        ComboBoxItem[] shared = new ComboBoxItem[0];
        readonly CheckBox shareOne;
        readonly CheckBox memory;
        FollowUps history;
        readonly DispatcherTimer expiry = new DispatcherTimer();
        bool Memory { get { return !Demo && memory.IsChecked == true; } }
        bool listing, saving, remember, archive, libraryOpen;
        string replay, storageWarning;
        readonly PasswordBox secret;
        Worker worker, idleHost;
        AutomationBridge automation;
        TaskCompletionSource<bool> dismiss;
        string token, demo, outcome, armedToken;
        bool ready, closing, stopping, sawPoint, finished;
        string speechError;
        IntPtr previous;
        Point home;

        public static Window Load(string resource)
        {
            using (var stream = typeof(App).Assembly.GetManifestResourceStream(resource))
                return Themed((Window)XamlReader.Load(stream));
        }

        T Get<T>(string id) where T : class { return (T)panel.FindName(id); }
        Button Btn(string id) { return Get<Button>(id); }
        void Visible(string id, bool value) { Get<UIElement>(id).Visibility = value ? Visibility.Visible : Visibility.Collapsed; }
        void Status(string s) { Get<TextBlock>("Status").Text = s; }
        // In the same order as the mode picker in Panel.xaml.
        enum Mode { Preview, Drive, Guide, Background, Realtime, WindowLive, Workspace, LiveDrive }
        Mode SelectedMode {
            get { return (Mode)mode.SelectedIndex; }
            set { mode.SelectedIndex = (int)value; }
        }
        bool Drive { get { return SelectedMode == Mode.Drive || SelectedMode == Mode.LiveDrive; } }
        bool Guide { get { return SelectedMode == Mode.Guide || SelectedMode == Mode.Realtime; } }
        static bool IsRealtime(Mode value) { return value == Mode.Realtime || value == Mode.WindowLive || value == Mode.Workspace || value == Mode.LiveDrive; }
        bool Realtime { get { return IsRealtime(SelectedMode); } }
        string LiveModel { get { return Realtime ? Get<TextBox>("LiveModel").Text.Trim() : ""; } }
        bool Cloud { get { return LiveModel.Length != 0; } }
        bool writing, nativeStreaming;
        bool Overview { get { return SelectedMode == Mode.Workspace && Get<CheckBox>("Overview").IsChecked == true; } }
        bool NativeVoice { get { return Cloud && Get<CheckBox>("NativeVoice").IsChecked == true; } }
        bool Background { get { return writing || SelectedMode == Mode.Background || (Realtime && !Guide && !Drive); } }
        bool TaskExecution { get { return (Drive || Background) && !Realtime && !writing && !Remote &&
            !LocalOnly && !Demo && !AppScope; } }

        void ResetAuthorization()
        {
            var combo = Get<ComboBox>("Authorization");
            combo.SelectedValuePath = "Tag";
            combo.SelectedValue = Remote || options.Strict || AppScope ? "cautious" :
                options.ExecutionMode == "autonomous" ? "task" : "smart";
        }
        bool Private { get { return shareOne.IsChecked == true; } }
        bool AppScope { get { return Background && SelectedMode != Mode.Workspace && Get<CheckBox>("AppScope").IsChecked == true; } }
        bool LocalOnly { get { return !Realtime && !Guide && Get<CheckBox>("LocalOnly").IsChecked == true; } }
        bool Demo { get { return !Remote && !LocalOnly && models.Text.Trim() == demo; } }

        App(bool test)
        {
            smoke = test;
            input = Get<TextBox>("Task");
            models = Get<ComboBox>("Provider");
            mode = Get<ComboBox>("Mode");
            InitModes();
            var modelOptions = Get<Expander>("ModelOptions");
            modelOptions.Collapsed += delegate { Visible("ModelOptions", false); };
            Btn("ModelShortcut").Click += delegate {
                bool open = !modelOptions.IsExpanded;
                Visible("ModelOptions", open);
                modelOptions.IsExpanded = open;
                if (open) models.Focus();
            };
            Microsoft.Win32.SystemEvents.UserPreferenceChanged += WatchTheme;
            shareOne = Get<CheckBox>("Private");
            memory = Get<CheckBox>("Memory");
            Get<TextBox>("LiveModel").TextChanged += delegate { ForgetTurns(); Refresh(); };
            expiry.Tick += delegate { RefreshHistory(); };
            Get<CheckBox>("LocalOnly").Checked += delegate { ForgetTurns(); Refresh(); };
            Get<CheckBox>("LocalOnly").Unchecked += delegate { Refresh(); };
            var commands = Get<ComboBox>("QuickCommands");
            commands.SelectionChanged += delegate {
                var item = commands.SelectedItem as ComboBoxItem;
                if (item == null || item.Tag == null) return;
                input.Text = (string)item.Tag;
                commands.SelectedIndex = 0;
                input.Focus();
                input.CaretIndex = input.Text.Length;
            };
            memory.Checked += delegate { Refresh(); };
            memory.Unchecked += delegate { carry.Dialogue.Clear(); ForgetTurns(); Refresh(); };
            Btn("Library").Click += delegate {
                if (!ready || worker != null || saving || speech.Active) return;
                var view = new LibraryView(panel, models.Text.Trim(), Private ? windows.SelectedItem as ComboBoxItem : null, endpoint);
                libraryOpen = true;
                try { view.Show(); }
                finally { libraryOpen = false; }
                if (view.Settings != null) SetPolicy(view.Settings);
                if (view.Replay != null) {
                    ForgetTurns();
                    SelectedMode = Mode.Preview;
                    input.Text = view.Replay;
                    replay = input.Text;
                    input.Focus();
                    Status("已载入预演，请核对模型和共享范围后开始");
                }
                Refresh();
            };
            Btn("ClearInk").Click += delegate { ink.Clear(); };
            ink.VisibilityChanged += visible => Visible("ClearInk", visible);
            Btn("CopyReply").Click += delegate {
                try { Clipboard.SetText(Get<TextBox>("ReplyText").Text); Status("已复制回答"); }
                catch (ExternalException) { Status("剪贴板正忙，请稍后重试"); }
            };
            Btn("PolishReply").Click += delegate {
                string draft = "请润色以下内容，保留原意，只返回润色后的正文。\n" + Get<TextBox>("ReplyText").Text;
                if (draft.Length > input.MaxLength) { Status("回答过长，请选取需要润色的部分"); return; }
                SelectedMode = Mode.Guide;
                input.Text = draft;
                input.Focus();
                Status("核对后点击开始指导，届时会共享当前画面");
            };
            Btn("WriteReply").Click += async delegate {
                if (!Private) shareOne.IsChecked = true;
                if (windows.SelectedItem == null) {
                    Get<ComboBox>("Windows").BringIntoView();
                    Status("请先选一个目标窗口，再点插入或改写选区");
                    return;
                }
                await Start(true);
            };
            Btn("NewChat").Click += delegate {
                SetReply("");
                carry.Dialogue.Clear();
                ForgetTurns();
                ResetRecent();
                input.Clear();
                Refresh();
                Status("已清除本次问答和最近的任务");
                input.Focus();
            };
            speech.Level += ShowLevel;
            speech.Preview += text => {
                if (Realtime && worker != null && !String.IsNullOrEmpty(text))
                    buddy.Label("Live · " + text);
                Get<TextBlock>("Interim").Text = text;
                Visible("Interim", !String.IsNullOrWhiteSpace(text));
            };
            release.Tick += delegate {
                if (Held()) return;
                release.Stop();
                speech.Stop(true);
            };
            InitScope();
            InitVoice();
            InitOrigin();
            InitRecovery();
            follow.Tick += FollowPointer;
            Btn("Settings").Click += delegate { ShowSettings(); };
            Get<CheckBox>("Speak").Unchecked += delegate { Silence(); };
            windows = Get<ComboBox>("Windows");
            partners = Get<ListBox>("Partners");
            partners.SelectionChanged += delegate { Refresh(); };
            foreach (string name in new[] { "Overview", "NativeVoice" }) {
                Get<CheckBox>(name).Checked += delegate { Refresh(); };
                Get<CheckBox>(name).Unchecked += delegate { Refresh(); };
            }
            Btn("ReviewJob").Click += delegate {
                if (worker != null) worker.Send(new { review_job = true });
            };
            Btn("ResumeJob").Click += delegate {
                if (worker != null) worker.Send(new { resume_job = true });
            };
            Btn("StopJob").Click += delegate {
                if (worker != null) worker.Send(new { stop_job = true });
            };
            Get<CheckBox>("AppScope").Checked += delegate {
                ResetAuthorization();
                ForgetTurns();
                Refresh();
            };
            Get<CheckBox>("AppScope").Unchecked += delegate { ForgetTurns(); Refresh(); };
            shareOne.Checked += async delegate { ForgetTurns(); await ListWindows(); };
            shareOne.Unchecked += delegate { ForgetTurns(); windows.Items.Clear(); Refresh(); };
            windows.SelectionChanged += delegate {
                partners.Items.Clear();
                if (windows.SelectedItem != null)
                    foreach (ComboBoxItem item in windows.Items)
                        if (item != windows.SelectedItem)
                            partners.Items.Add(new ListBoxItem { Content = item.Content, Tag = item });
                ForgetTurns();
                Refresh();
            };
            Btn("Reload").Click += async delegate { await ListWindows(); };
            recent = Get<ComboBox>("Recent");
            ResetRecent();
            recent.SelectionChanged += delegate {
                if (recent.SelectedIndex <= 0) return;
                input.Text = (string)recent.SelectedItem;
                recent.SelectedIndex = 0;
                SelectedMode = Mode.Preview;
                input.Focus();
                input.SelectAll();
            };
            secret = Get<PasswordBox>("Secret");
            Btn("Save").Click += async delegate { await Credential(false); };
            Btn("Forget").Click += async delegate { await Credential(true); };
            secret.PasswordChanged += delegate { Btn("Save").IsEnabled = secret.SecurePassword.Length > 0; };
            Btn("Save").IsEnabled = false;
            handle = new WindowInteropHelper(panel).EnsureHandle();
            foregroundTimer.Tick += delegate { RefreshForeground(); };
            CaptureProtection.Register(panel);
            panel.MaxHeight = SystemParameters.WorkArea.Height;
            Get<DockPanel>("Header").MouseLeftButtonDown += (s, e) => panel.DragMove();
            Btn("Quit").Click += delegate { panel.Close(); };
            Btn("Hide").Click += delegate { Collapse(); };
            Btn("Start").Click += async delegate { await Start(); };
            Btn("Stop").Click += delegate { Stop(); };
            Btn("Allow").Click += delegate { Answer(true); };
            Btn("Deny").Click += delegate { Answer(false); };
            Btn("Mic").Click += async delegate { await Dictate(); };
            input.TextChanged += delegate { replay = null; Refresh(); };
            input.PreviewKeyDown += async (s, e) => {
                if (e.Key == Key.Enter && Keyboard.Modifiers == ModifierKeys.None) {
                    e.Handled = true;
                    await Start();
                }
            };
            mode.SelectionChanged += delegate {
                Get<CheckBox>("AppScope").IsChecked = false;
                partners.UnselectAll();
                Get<CheckBox>("Overview").IsChecked = false;
                Get<CheckBox>("NativeVoice").IsChecked = false;
                ResetAuthorization();
                if (Background) shareOne.IsChecked = true;
                if (Drive) shareOne.IsChecked = false;
                Get<CheckBox>("Vision").IsChecked = false;
                RefreshHistory();
                Refresh();
            };
            models.AddHandler(TextBox.TextChangedEvent, new TextChangedEventHandler((s, e) => {
                ForgetTurns();
                endpoint = "";
                secret.Clear();
                Get<CheckBox>("Saved").IsChecked = false;
                Refresh();
            }));
            panel.PreviewKeyDown += (s, e) => {
                if (token != null && e.Key == Key.Y && !e.IsRepeat && Keyboard.Modifiers == ModifierKeys.None) {
                    armedToken = token;
                    e.Handled = true;
                }
                if (e.Key == Key.Escape) {
                    e.Handled = true;
                    Silence();
                    if (worker != null) Stop();
                    else if (ink.Visible) ink.Clear();
                    else Collapse();
                }
            };
            panel.PreviewKeyUp += (s, e) => {
                if (token != null && token == armedToken && e.Key == Key.Y && Keyboard.Modifiers == ModifierKeys.None) {
                    armedToken = null;
                    e.Handled = true;
                    Answer(true);
                }
            };
            panel.Closing += (s, e) => {
                closing = true;
                if (worker != null) { e.Cancel = true; Stop(); }
            };
            panel.Closed += delegate {
                CancelUpdate();
                foregroundTimer.Stop();
                Microsoft.Win32.SystemEvents.UserPreferenceChanged -= WatchTheme;
                if (automation != null) automation.Dispose();
                if (idleHost != null) idleHost.Dispose();
                bindings.ReleaseUnused(new int[0], id => UnregisterHotKey(handle, id));
                follow.Stop();
                ForgetOrigin();
                var trayIcon = tray.Icon;
                tray.Dispose();
                if (trayIcon != null) trayIcon.Dispose();
                expiry.Stop();
                release.Stop();
                speech.Dispose();
                Silence();
                if (speaker != null) speaker.Dispose();
            };
            panel.Loaded += Initialize;
            Refresh();
        }

        async void Initialize(object sender, RoutedEventArgs args)
        {
            panel.Loaded -= Initialize;
            if (!smoke)
            {
                tray.Icon = System.Drawing.Icon.ExtractAssociatedIcon(Forms.Application.ExecutablePath);
                tray.Text = "Freefall";
                tray.Visible = true;
                tray.MouseClick += (s, e) => { if (e.Button == Forms.MouseButtons.Left) ShowPanel(); };
                var menu = new Forms.ContextMenuStrip();
                menu.Items.Add("打开 Freefall", null, (s, e) => ShowPanel());
                menu.Items.Add("启动引导与诊断", null, (s,e) => { ShowPanel(); ShowSetup(); });
                menu.Items.Add("设置", null, (s,e) => { ShowPanel(); ShowSettings(); });
                menu.Items.Add("检查更新", null, (s,e) => CheckUpdates(false));
                menu.Items.Add("停止任务", null, (s, e) => Stop());
                menu.Items.Add("清除屏幕标注", null, (s, e) => ink.Clear());
                menu.Items.Add("退出", null, (s, e) => panel.Close());
                tray.ContextMenuStrip = menu;
                HwndSource.FromHwnd(handle).AddHook(WindowMessage);
                try { Bind(DesktopOptions.Read(), null); }
                catch (Exception) { Bind(new DesktopOptions(), null); }
                ApplyAppearance();
            }
            try
            {
                string selected = null;
                using (var catalog = new Worker(Worker.Request.Models))
                {
                    int code = await catalog.Read(msg => {
                        if ((string)msg["type"] != "models") throw new InvalidOperationException((string)msg["text"]);
                        selected = (string)msg["selected"];
                        if (!smoke) {
                            SetPolicy((Dictionary<string, object>)msg["settings"]);
                            if ((bool)msg["storage_error"])
                                Get<TextBlock>("Policy").Text = "本地记录暂时不可用，已关闭长期记忆和历史。";
                        }
                        windowLimit = (int)msg["max_windows"];
                        Get<CheckBox>("CanvasScope").Content = "合成同进程窗口（最多 " + windowLimit + " 个）";
                        Get<TextBox>("DecisionProvider").Text = (string)msg["decision_provider"];
                        Get<TextBox>("LiveModel").Text = (string)msg["live_model"];
                        foreach (string spec in (IEnumerable)msg["options"]) models.Items.Add(spec);
                    });
                    if (code != 0 || models.Items.Count == 0) throw new InvalidOperationException("无法加载模型，请检查项目环境。");
                }
                if (closing) return;
                projectModel = selected;
                demo = (string)models.Items[0];
                models.SelectedItem = smoke ? demo : selected;
                ready = true;
                if (!smoke) shareOne.IsChecked = options.Single || options.RequireWindow || options.ExcludedApps != "";
                Refresh();
                Status(Demo ? "就绪 · 可直接试用离线演示" : "已加载 .env · " + selected);
                input.Focus();
                if (!smoke && !SetupComplete()) ShowSetup();
                else if (!smoke && options.Tray) Collapse();
                if (!smoke && options.AutoUpdate && !closing) CheckUpdates(true);
                if (smoke) {
                    CheckPresentation();
                    Smoke.CheckSettings();
                    CheckRecovery();
                    ShowSetup();
                    Smoke.CheckLibrary(new LibraryView(panel, demo, null));
                    Smoke.CheckVoice();
                    await LoadDevices();
                    ApplyAppearance();
                    ShowSettings();
                    if (!loadedDevices || CloudVoice || Choice("Microphone") != null)
                        throw new InvalidOperationException("Voice settings did not initialize");
                    SetReply("多行回答\n第二行");
                    if (!Get<UIElement>("ReplyCard").IsVisible || !Get<TextBox>("ReplyText").Text.Contains("第二行"))
                        throw new InvalidOperationException("Reply actions unavailable");
                    await Start();
                }
            }
            catch (Exception e) {
                Status(e.Message);
                if (smoke) { Console.Error.WriteLine(e); Application.Current.Shutdown(2); }
                else if (!ready) ShowSetup();
            }
        }

        IntPtr WindowMessage(IntPtr hwnd, int message, IntPtr w, IntPtr l, ref bool handled)
        {
            if (message == HotKey) {
                handled = true;
                if (updateDialogOpen) return IntPtr.Zero;
                var action = bindings.Resolve(options.Keys, w.ToInt32());
                if (settings != null && action != ShortcutAction.Unknown && RecordExisting(action)) return IntPtr.Zero;
                if (action == ShortcutAction.Stop) {
                    Stop();
                    if (worker == null && speech.Active) { speech.Dispose(); Refresh(); Status("听写已取消"); }
                    return IntPtr.Zero;
                }
                if (action == ShortcutAction.Unknown || setupOpen || libraryOpen || settings != null || summoning || inserting) return IntPtr.Zero;
                if (action == ShortcutAction.Talk) {
                    Silence();
                    if (worker == null && !speech.Active) {
                        ShowPanel();
                        panel.Dispatcher.BeginInvoke(new Action(async () => await Dictate(true)));
                    }
                }
                else if (panel.IsActive && worker == null) Collapse();
                else Summon();
            }
            return IntPtr.Zero;
        }

        void ShowPanel()
        {
            if (worker == null) buddy.Hide();
            panel.Show();
            panel.Activate();
            if (worker == null) input.Focus();
        }

        void Collapse()
        {
            release.Stop();
            Silence();
            if (speech.Active && worker == null) { speech.Dispose(); Refresh(); Status("听写已取消"); }
            panel.Hide();
        }

        async Task ListWindows()
        {
            if (listing || !Private) return;
            listing = true;
            windows.Items.Clear();
            Refresh();
            Status("正在查找可共享的窗口…");
            try
            {
                int own = System.Diagnostics.Process.GetCurrentProcess().Id;
                using (var catalog = new Worker(Worker.Request.Windows))
                {
                    int code = await catalog.Read(msg => {
                        if (!Private || closing) return;
                        if ((string)msg["type"] != "windows") throw new InvalidOperationException((string)msg["text"]);
                        foreach (Dictionary<string, object> item in (IEnumerable)msg["options"]) {
                            var id = (Dictionary<string, object>)item["window"];
                            if (Convert.ToInt32(id["pid"]) == own) continue;
                            windows.Items.Add(new ComboBoxItem {
                                Content = String.Format("{0}  ·  {1} / {2}", item["title"], id["pid"], id["hwnd"]), Tag = id
                            });
                        }
                    });
                    if (Private) Status(code == 0 && windows.Items.Count > 0 ? "请从列表中选择一个窗口" : "没有可共享窗口，请刷新");
                    else Status("已切换到整屏共享");
                }
            }
            catch (Exception e) { Status(e.Message); }
            finally { listing = false; Refresh(); }
        }

        async Task Credential(bool forget)
        {
            if (saving || worker != null || Demo) return;
            if (forget && MessageBox.Show(panel, "删除此模型和当前服务地址对应的已保存密钥？",
                "Freefall", MessageBoxButton.YesNo, MessageBoxImage.Question, MessageBoxResult.No) != MessageBoxResult.Yes)
                return;
            saving = true;
            Refresh();
            try {
                using (var vault = new Worker()) {
                    var data = new { endpoint, credential = forget ? "forget" : "save", provider = models.Text.Trim(),
                                     key = forget ? "" : secret.Password };
                    secret.Clear();
                    await vault.Submit(data);
                    int code = await vault.Read(msg => {
                        if ((string)msg["type"] != "credential") throw new InvalidOperationException((string)msg["text"]);
                    });
                    if (code != 0) throw new InvalidOperationException("无法访问 Windows 凭据管理器");
                    Get<CheckBox>("Saved").IsChecked = !forget;
                    Status(forget ? "已删除保存的密钥" : "已保存到 Windows 凭据管理器 · 仅用于当前模型和服务地址");
                }
            }
            catch (Exception e) { Status(e.Message); }
            finally { saving = false; Refresh(); }
        }

        void ResetRecent()
        {
            recent.Items.Clear();
            recent.Items.Add("最近的任务 · 仅本次打开期间");
            recent.SelectedIndex = 0;
            Visible("Recent", false);
        }

        void ForgetTurns()
        {
            history = null;
            Get<CheckBox>("Transfer").IsChecked = false;
            RefreshHistory();
            Details("");
            Silence();
            ink.Clear();
        }

        void RefreshHistory()
        {
            expiry.Stop();
            double remaining = history == null ? 0 : history.Prune();
            if (remaining > 0) {
                expiry.Interval = TimeSpan.FromSeconds(Math.Ceiling(remaining));
                expiry.Start();
            } else history = null;
            bool current = Memory && history != null && history.Request(mode.SelectedIndex) != null;
            var turns = Get<Expander>("Turns");
            turns.Header = current ? "本次追问摘要 · " + history.Count + " 轮" : "";
            if (!current) turns.IsExpanded = false;
            Get<TextBox>("History").Text = current ? history.Summary() : "";
            Visible("Turns", current);
            Get<TextBlock>("Hint").Text = current ? "接着上次的回答继续问…" : "想让我在屏幕上做什么？";
        }

        ComboBoxItem[] SelectedWindows()
        {
            var first = windows.SelectedItem as ComboBoxItem;
            if (!Private || first == null) return new ComboBoxItem[0];
            if (SelectedMode != Mode.Workspace) return new[] { first };
            return new[] { first }.Concat(partners.SelectedItems.Cast<ListBoxItem>()
                .Select(i => (ComboBoxItem)i.Tag)).ToArray();
        }

        static string WindowNames(ComboBoxItem[] items)
        {
            return String.Join("\n", items.Select((item, index) => (index + 1) + " · " + item.Content));
        }

        void SetPolicy(Dictionary<string, object> settings)
        {
            remember = (bool)settings["long_memory"];
            archive = (bool)settings["archive"];
            Get<TextBlock>("Policy").Text = (remember ? "长期记忆已开启 · 向规划模型附带相关偏好和近期任务。 " : "") +
                (archive ? "本机保存任务历史。" : "");
        }

        void Refresh()
        {
            Btn("Settings").IsEnabled = ready && worker == null && !speech.Active && !saving;
            Get<StackPanel>("Original").IsEnabled = worker == null && !speech.Active;
            Btn("Library").IsEnabled = ready && worker == null && !speech.Active && !saving;
            Visible("Hint", input.Text.Length == 0);
            Visible("AudioMeter", speech.Active);
            Btn("Mic").Content = speech.Active ? "结束听写" : "听写";
            Visible("Compose", !Realtime);
            if (Realtime) Get<Expander>("ModelOptions").IsExpanded = false;
            Get<TextBlock>("ModelName").Text = (Remote ? "独立 Brain" : LocalOnly ? "本地指令" : models.Text) + "  ⌄";
            Btn("ModelShortcut").IsEnabled = !Remote && !LocalOnly && !speech.Active && !saving;
            Get<TextBlock>("ActionHint").Text = Realtime ? "连按两次 Esc 结束" : "Enter 发送   ·   Shift + Enter 换行";
            Visible("Streaming", Realtime);
            Visible("Mic", !Realtime);
            Visible("AutoSend", !Realtime);
            Visible("Recent", !Realtime && recent.Items.Count > 1);
            Btn("Start").Content = TaskExecution && options.ExecutionMode == "autonomous" ? "自主执行" :
                Realtime ? "启动 Live" : Background ? "后台执行" : Drive ? "请求控制" :
                Guide ? "开始指导" : Demo ? "试用演示  ↵" : "开始预演  ↵";
            bool editable = !saving && !speech.Active;
            Get<Expander>("VoiceSettings").IsEnabled = editable && worker == null;
            Visible("ExecutionOptions", !Realtime && !Guide);
            Visible("QuickCommands", LocalOnly);
            Visible("ExecutionSummary", TaskExecution);
            Get<TextBlock>("ExecutionSummary").Text = options.Strict ? "谨慎模式 · 逐步确认" :
                options.ExecutionMode == "smart" ? "智能模式 · 自动导航，写入前确认" :
                "自主模式 · 直接执行，不逐步确认 · 连按两次 Esc 停止";
            Visible("AppScope", Background && SelectedMode != Mode.Workspace);
            Get<CheckBox>("AppScope").IsEnabled = editable && !options.RequireWindow && options.ExcludedApps == "";
            Visible("Authorization", Realtime && Background && !AppScope);
            Get<ComboBox>("Authorization").IsEnabled = editable && !options.Strict && !Remote;
            Get<CheckBox>("LocalOnly").IsEnabled = editable && !Remote;
            Visible("NativeVoice", Cloud);
            Get<CheckBox>("Speak").IsEnabled = !NativeVoice;
            Visible("DecisionModel", TaskExecution && options.ExecutionMode == "smart");
            Btn("PolishReply").IsEnabled = editable && !Demo && !LocalOnly;
            Btn("WriteReply").IsEnabled = options.AllowDrive && editable && !listing && !Drive && !Realtime && !AppScope && worker == null;
            Get<StackPanel>("ExecutionOptions").IsEnabled = editable;
            memory.IsEnabled = editable && !Demo && !LocalOnly;
            Btn("NewChat").IsEnabled = editable;
            models.IsEnabled = editable && !LocalOnly && !Remote;
            secret.IsEnabled = !Remote && !Demo && editable && !Cloud && !LocalOnly;
            Get<DockPanel>("Vault").IsEnabled = !Remote && !Demo && editable && !Cloud && !LocalOnly;
            mode.IsEnabled = editable && input.Text != replay;
            for (int i = 1; i < mode.Items.Count; i++)
                ((ComboBoxItem)mode.Items[i]).IsEnabled = Remote && (Mode)i == Mode.Workspace ? false :
                    !options.AllowDrive && (Mode)i != Mode.Guide && (Mode)i != Mode.Realtime ? false :
                    LocalOnly ? (Mode)i == Mode.Drive || (Mode)i == Mode.Background :
                    !Demo || IsRealtime((Mode)i);
            RefreshModes();
            Get<CheckBox>("AutoSend").IsEnabled = !Demo && editable;
            windows.IsEnabled = editable;
            recent.IsEnabled = editable;
            if (Demo && !Realtime) SelectedMode = Mode.Preview;
            shareOne.IsEnabled = !Background && !Drive && editable;
            Visible("Vision", !Remote && Cloud && !Demo);
            bool workspace = SelectedMode == Mode.Workspace;
            shareOne.Content = AppScope ? "共享所选应用的活动窗口" : workspace ? "仅共享已选窗口" : "只共享一个窗口";
            Visible("Collaboration", workspace);
            var selected = SelectedWindows();
            Get<TextBlock>("PartnerHint").Text = "先选起始窗口，再选择协作窗口，共 2 至 " + windowLimit + " 个";
            Get<TextBlock>("ScopeList").Text = workspace ? (selected.Length > windowLimit ?
                "已超出窗口数量上限，请减少选择。" : WindowNames(selected)) : "";
            Visible("Picker", Private);
            Btn("Reload").IsEnabled = !listing && editable;
            Btn("Start").IsEnabled = ready && worker == null && !speech.Active && !listing && !saving &&
                (!Private || (!Drive && windows.SelectedItem != null)) &&
                (!Background || Private) &&
                (!workspace || (selected.Length >= 2 && selected.Length <= windowLimit)) &&
                (Realtime ? Cloud && !options.LocalVoice || (!Remote && !Cloud && Guide && !Demo && !String.IsNullOrWhiteSpace(models.Text)) :
                 Demo || (!String.IsNullOrWhiteSpace(input.Text) && (LocalOnly || !String.IsNullOrWhiteSpace(models.Text))));
            RefreshScope(editable);
            if (!Private && (options.RequireWindow || options.ExcludedApps != "" && !MaskScreen)) Btn("Start").IsEnabled = false;
            string scope = CanvasScope ? "同进程窗口合成画面" : MaskScreen ? "遮蔽后的屏幕" : AppScope ? "所选进程的活动窗口和弹窗" : Private ? "所选窗口（支持移动和缩放）" : Get<ComboBox>("ScreenIndex").Text;
            Get<TextBlock>("Disclosure").Text = Remote ? "独立 Brain · " + options.BrainUrl + " · 确认后共享任务和" + scope + (Realtime ? "及麦克风原声" : "") + (Drive || Background ? "，逐步授权" : "") :
                LocalOnly ?
                "仅在本地解析指令并截取" + scope + "。不调用模型。无法识别时停止，实际操作仍需授权。" :
                Realtime && Background ?
                (Cloud ? LiveModel + " · 持续发送麦克风原声、当前窗口画面和控件信息。" +
                    (Overview ? "全部所选窗口同时可见，任务授权可按确认的委派计划自动切换。" :
                        workspace ? "按上方编号切换，每次切换需授权。" : "新窗口需要单独授权。") +
                    (Demo ? "选择规划模型后可委派任务。" : "复杂任务经授权后交给 " + models.Text + "。") +
                    "写入和按钮操作需确认，重新说话可取消待确认操作，连按两次 Esc 停止。" : "请填写实时模型，并选择要操作的窗口。") :
                Realtime ?
                (Cloud ? LiveModel + " · 持续发送麦克风原声和" + scope + "的变化画面。" :
                 models.Text + " · 本地持续听写，逐句发送文字和" + scope + "的截图。") +
                (Drive ? " 全局鼠标键盘控制，每步按 Y 授权，连按两次 Esc 停止。" :
                 " 只讲解和标注，连按两次 Esc 停止。建议佩戴耳机。") :
                Drive && Private ? "单窗口共享不允许全局控制。请选后台、预演或指导模式。" :
                Demo ? "离线演示 · 截取" + scope + "，按预设步骤预演。无需密钥，不上传、不点击。"
                : models.Text + (endpoint == "" ? "" : " · " + endpoint) + " · 将任务与" + scope + "的截图发给此模型。" +
                  (Background ? " 只在所选窗口操作可识别的控件。连按两次 Esc 停止。" :
                   Drive ? " 授权后可操作电脑。风险操作需按 Y 确认，连按两次 Esc 停止。" :
                   Guide ? " 只显示标注和说明。" : " 预演不会操作电脑。") +
                  (Memory ? " 附带同一模式和范围内的近期问答摘要。" : "");
        }

        void Silence()
        {
            StopAudio();
            if (speaker != null) speaker.SpeakAsyncCancelAll();
        }

        void Speak(string text)
        {
            if (nativeStreaming || NativeVoice || Get<CheckBox>("Speak").IsChecked != true || String.IsNullOrWhiteSpace(text)) return;
            if (spokenChars + text.Length > ReplyBudget) return;
            spokenChars += text.Length;
            Narrate(text);
        }

        async Task Dictate(bool hold = false)
        {
            if (worker != null || closing || !ready || listing || saving || Realtime) return;
            Silence();
            if (speech.Active) { speech.Stop(); return; }
            ConfigureInput();
            Status((speech.InputEngine == "bailian" ? "百炼云端听写" : "本地听写") +
                (hold ? " · 松开后核对文字" : " · 最长 45 秒，再按一次结束"));
            if (hold) release.Start();
            var voice = new VoiceRequest(hold && !Demo && Get<CheckBox>("AutoSend").IsChecked == true, input.Text);
            ResetLevel();
            var listening = speech.Listen(voice, text => {
                input.AppendText(text);
                input.CaretIndex = input.Text.Length;
            }, async (msg, released) => {
                release.Stop();
                Status(msg);
                Refresh();
                if (!closing && panel.IsVisible && voice.CanSubmit(input.Text, released))
                    await Start();
            }, () => !hold || Held());
            Refresh();
            await listening;
        }

        void Details(string text)
        {
            var box = Get<TextBox>("Details");
            box.Text = text;
            Visible("Details", !String.IsNullOrEmpty(text));
            box.ScrollToEnd();
        }

        void SetReply(string text)
        {
            Get<TextBox>("ReplyText").Text = text;
            Visible("ReplyCard", !String.IsNullOrWhiteSpace(text));
        }

        async Task Start(bool writeReply = false)
        {
            if (updateDialogOpen) return;
            if (worker != null || !(writeReply ? Btn("WriteReply") : Btn("Start")).IsEnabled) return;
            writing = writeReply;
            if (!writing) SetReply("");
            if (smoke && (!Demo || SelectedMode != Mode.Preview)) { Application.Current.Shutdown(3); return; }
            actions.Clear();
            if (automation != null) { automation.Dispose(); automation = null; }
            ink.Clear();
            Silence();
            spokenChars = 0;
            dismiss = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
            Details("");
            stopping = sawPoint = finished = false;
            outcome = null;
            speechError = null;
            home = panel.PointToScreen(new Point(32, 34));
            try
            {
                if (idleHost != null && !idleHost.Reusable) { idleHost.Dispose(); idleHost = null; }
                storageWarning = null;
                worker = idleHost ?? new Worker(Worker.Request.Host);
                idleHost = null;
                shared = SelectedWindows();
                activeWindow = 0;
                recovery = new Recovery();
                var request = new { endpoint, draw = options.Draw, draw_visible = !options.HideInkFromCapture(),
                                    policy = Privacy(), canvas = CanvasScope, mask = MaskScreen,
                                    screen_index = ScreenIndex, transfer = Transfer(), brain_url = Remote ? options.BrainUrl : "", dialogue = recovery.Dialogue, text = Demo ? "Demo" : input.Text.Trim(), provider = models.Text.Trim(),
                                    application_scope = AppScope, local_only = LocalOnly, motion_tolerance = options.Tolerance,
                                    execution_mode = TaskExecution ? options.ExecutionMode : null,
                                    overview = Overview, native_voice = NativeVoice,
                                    authorization = Realtime && Background && !AppScope && !Remote ?
                                        (string)((ComboBoxItem)Get<ComboBox>("Authorization").SelectedItem).Tag : null,
                                    decision_provider = Get<TextBox>("DecisionProvider").Text.Trim(),
                                    memory = Memory && !LocalOnly, history = !LocalOnly && Memory && history != null ? history.Request(mode.SelectedIndex) : null,
                                    @private = Private, window = Private ? shared[0].Tag : null,
                                    partners = shared.Skip(1).Select(i => i.Tag).ToArray(),
                                    background = Background, uia = Private && !CanvasScope && (!Demo || Cloud),
                                    saved = !Demo && Get<CheckBox>("Saved").IsChecked == true,
                                    key = Remote || Cloud || LocalOnly ? "" : secret.Password, live = Drive, guide = Guide,
                                    archive, long_memory = remember, replay = !Realtime && input.Text == replay,
                                    live_drive = SelectedMode == Mode.LiveDrive,
                                    vision = !Remote && Cloud && !Demo && Get<CheckBox>("Vision").IsChecked == true,
                                    realtime = Realtime, live_model = LiveModel, microphone = Choice("Microphone") };
                if (writing || request.uia) automation = new AutomationBridge(ink, request.window, Background);
                if (!writing && !Demo && !Realtime) {
                    const int historyLimit = 10;
                    int existing = recent.Items.IndexOf(request.text);
                    if (existing > 0) recent.Items.RemoveAt(existing);
                    recent.Items.Insert(1, request.text);
                    if (recent.Items.Count > historyLimit + 1) recent.Items.RemoveAt(recent.Items.Count - 1);
                    Visible("Recent", true);
                }
                if (!writing) secret.Clear();
                Visible("Editor", false);
                Visible("Stop", true);
                Status("正在启动…");
                panel.Hide();
                WatchWindow(request.canvas ? null : request.window);
                buddy.Show(home, "正在准备…");
                buddy.Label("正在分析…", Buddy.State.Thinking);
                if (!smoke && !writing) {
                    string area = AppScope || CanvasScope ? "应用" : Private ? "窗口" : MaskScreen ? "遮蔽屏幕" : "屏幕";
                    string receiver = Remote ? new Uri(options.BrainUrl).Host : Cloud ? LiveModel : Demo || LocalOnly ? "本机" : models.Text;
                    if (receiver.Length > 32) receiver = receiver.Substring(0, 31) + "…";
                    ShowSharing((Realtime ? "麦克风 + " : "") + area + "  ·  " + receiver);
                }
                LogBrain(Remote ? "独立服务 · 请求开始" : "本机 · 请求开始");
                int code = await RunRequest(writing ? (object)new { policy = Privacy(), write_answer = Get<TextBox>("ReplyText").Text,
                    window = request.window } : request, request.uia, request.window);
                if (outcome == null) outcome = "任务未完成 · " + (code == 0 ? "没有结果" : "请检查模型和环境");
                if (smoke && buddy.Visible) Smoke.Check(ink, Forms.Screen.FromHandle(handle).Bounds);
                if ((ink.Visible || sawPoint) && !stopping)
                    await Task.WhenAny(Task.Delay(Guide && sawPoint ? 2500 : 850), dismiss.Task);
                if (smoke) Application.Current.Shutdown(code == 0 && sawPoint && finished && buddy.Visible && ink.Visible ? 0 : 4);
            }
            catch (Exception e) {
                outcome = e.Message;
                if (smoke) Application.Current.Shutdown(5);
            }
            finally
            {
                if (sharing != null) { var badge = sharing; sharing = null; sharingStop = null; badge.Close(); }
                LogBrain(stopping ? "已撤销" : "请求结束");
                recovery = null;
                wake = null;
                if (Realtime) {
                    speech.Dispose();
                    nativeStreaming = false;
                    Visible("JobProgress", false);
                    Visible("ReviewJob", false);
                    Visible("OnAir", false);
                    Visible("ResumeJob", false);
                    Visible("StopJob", false);
                    tray.Text = "Freefall";
                }
                if (worker != null) {
                    if (!closing && !smoke && worker.Reusable) idleHost = worker;
                    else worker.Dispose();
                }
                worker = null;
                shared = new ComboBoxItem[0];
                buddy.Hide();
                if (!finished || stopping || smoke) ink.Clear();
                if (automation != null) automation.Finish();
                token = null;
                Visible("Consent", false);
                Visible("Stop", false);
                Visible("Editor", true);
                ResetAuthorization();
                Get<CheckBox>("AppScope").IsChecked = false;
                bool wrote = writing;
                writing = false;
                if (!wrote && (Realtime || !Guide)) SelectedMode = Realtime && !Demo ? Mode.Guide : Mode.Preview;
                Refresh();
                string result = stopping ? "任务已停止" : speechError ?? outcome;
                Status(storageWarning == null ? result : result + " · " + storageWarning);
                if (closing) panel.Close();
                else if (!smoke) {
                    RefreshForeground();
                    if (!paused || stopping) ShowPanel();
                }
            }
        }

        async Task AutomationRequest(Dictionary<string, object> msg)
        {
            var current = worker;
            object response;
            try { response = await automation.Request(msg); }
            catch (Exception) { response = new { failed = true }; }
            if (current == worker && !stopping)
                await current.Reply(new { id = msg["id"], uia = response });
        }

        async void ListenContinuously()
        {
            var session = worker;
            int sequence = session.Sequence;
            Func<bool> active = () => worker == session && session.Sequence == sequence && session.Submitted && !stopping;
            ConfigureInput(localSession: true);
            await speech.Listen(new VoiceRequest(false, ""), words => {
                if (!active() || String.IsNullOrWhiteSpace(words)) return;
                if (speaker != null && speaker.State == SynthesizerState.Speaking) return;
                session.Send(new { utterance = words });
            }, (message, released) => {
                if (!active()) return;
                if (speech.DeviceLost && recovery != null) recovery.Reason = "microphone";
                speechError = message;
                Details(message);
                session.Send(new { finish = true });
            }, active, true);
        }

        void Record(string text)
        {
            if (actions.Count >= 40) actions.Dequeue();
            actions.Enqueue(text);
            Details(String.Join("\n", actions));
        }

        void Event(Dictionary<string, object> msg)
        {
            if (stopping || (recovery != null && recovery.Reason == "sleep")) return;
            string text = msg.ContainsKey("text") ? (string)msg["text"] : "";
            switch ((string)msg["type"])
            {
                case "connected":
                    LogBrain("已连接独立 Brain");
                    Status(text);
                    break;
                case "added":
                    shared = shared.Concat(new[] { new ComboBoxItem {
                        Content = (string)msg["title"], Tag = msg["identity"]
                    } }).ToArray();
                    Record("已加入窗口 " + shared.Length + " · " + msg["title"]);
                    break;
                case "app_window":
                    if (!AppScope) throw new InvalidOperationException();
                    shared[0] = new ComboBoxItem { Content = msg["title"], Tag = msg["identity"] };
                    automation.Dispose();
                    ink.Clear();
                    automation = new AutomationBridge(ink, shared[0].Tag, true);
                    WatchWindow(shared[0].Tag);
                    Record("当前应用窗口 · " + msg["title"]);
                    buddy.Label("应用窗口 · " + msg["title"]);
                    break;
                case "scope":
                    activeWindow = (int)msg["window"] - 1;
                    automation.Dispose();
                    ink.Clear();
                    automation = new AutomationBridge(ink, shared[activeWindow].Tag, Background);
                    WatchWindow(shared[activeWindow].Tag);
                    Record("当前窗口 " + (activeWindow + 1) + " · " + shared[activeWindow].Content);
                    buddy.Label("Live · 窗口 " + (activeWindow + 1));
                    break;
                case "job":
                    Visible("ReviewJob", msg.ContainsKey("needs_review") && (bool)msg["needs_review"]);
                    Visible("JobProgress", true);
                    var meter = Get<ProgressBar>("JobMeter");
                    meter.IsIndeterminate = !msg.ContainsKey("total") && (string)msg["state"] == "running";
                    if (msg.ContainsKey("total")) {
                        meter.Maximum = (int)msg["total"];
                        meter.Value = (int)msg["completed"];
                    } else if ((string)msg["state"] == "done") meter.Value = meter.Maximum;
                    Get<TextBlock>("JobLabel").Text = text;
                    Visible("ResumeJob", msg.ContainsKey("resumable") && (bool)msg["resumable"]);
                    Visible("StopJob", (string)msg["state"] == "running");
                    Record(text);
                    buddy.Label(text);
                    break;
                case "playback":
                    nativeStreaming = false;
                    Record(text);
                    Status(text);
                    break;
                case "level":
                    ShowLevel((int)msg["value"]);
                    break;
                case "listening":
                    nativeStreaming = msg.ContainsKey("native_voice") && (bool)msg["native_voice"];
                    Visible("OnAir", true);
                    tray.Text = "Freefall · Live 麦克风和屏幕共享中";
                    Status("Live · 正在聆听 · 连按两次 Esc 停止");
                    buddy.Label("● Live · 正在聆听");
                    Details("");
                    if ((bool)msg["local"]) ListenContinuously();
                    break;
                case "activity":
                    if ((msg.ContainsKey("interrupted") && (bool)msg["interrupted"]) || (bool)msg["active"]) {
                        Silence();
                        buddy.Label("● Live · 正在聆听");
                    }
                    break;
                case "transcript":
                    bool user = (string)msg["role"] == "user";
                    string line = (user ? "你　" : "Freefall　") + text;
                    buddy.Label("Live · " + text);
                    if ((bool)msg["final"]) {
                        if (recovery != null && Get<CheckBox>("ResumeContext").IsChecked == true)
                            recovery.Remember(user, text);
                        RememberTurn(user, text);
                        Record(line);
                        if (user) Silence(); else { SetReply(text); Speak(text); }
                    } else Details(String.Join("\n", actions.Concat(new[] { line })));
                    break;
                case "turn":
                    if (Memory && msg.ContainsKey("history")) {
                        history = new FollowUps((Dictionary<string, object>)msg["history"], mode.SelectedIndex);
                        RefreshHistory();
                    }
                    Status("Live · 正在聆听 · 连按两次 Esc 停止");
                    break;
                case "target":
                    var target = (ArrayList)msg["point"];
                    buddy.Fly(new Point(Convert.ToDouble(target[0]), Convert.ToDouble(target[1])));
                    break;
                case "confirm":
                    buddy.Label("等待你确认", Buddy.State.Waiting);
                    Silence();
                    token = (string)msg["id"];
                    previous = GetForegroundWindow();
                    string scope = "";
                    if (Background) {
                        int index = msg.ContainsKey("window") ? (int)msg["window"] - 1 : activeWindow;
                        scope = (msg.ContainsKey("window") || (bool)msg["action"]) ?
                            "窗口 " + (index + 1) + " · " + shared[index].Content : WindowNames(shared);
                    }
                    Get<TextBlock>("Prompt").Text = Background ? scope + "\n" + text : text;
                    var candidates = Get<ComboBox>("NewWindow");
                    candidates.ItemsSource = msg.ContainsKey("choices") ? (IEnumerable)msg["choices"] : null;
                    candidates.SelectedIndex = -1;
                    Visible("NewWindow", candidates.ItemsSource != null);
                    Visible("Consent", true);
                    bool action = (bool)msg["action"] && !Background;
                    // Mouse movement during a live command is always a takeover.
                    Btn("Allow").IsEnabled = !action;
                    Btn("Allow").Content = action ? "请按 Y 确认" : "仅允许这一次";
                    Status(action ? "按 Y 允许 · 移动鼠标会中断操作 · 60 秒后拒绝" : "等待授权 · 60 秒后自动拒绝");
                    ShowPanel();
                    Btn("Deny").Focus();
                    break;
                case "dismiss":
                    buddy.Label("正在分析…", Buddy.State.Thinking);
                    if (token == (string)msg["id"]) { token = null; Visible("Consent", false); panel.Hide(); }
                    break;
                case "status":
                    Status(text);
                    if (actions.Count == 0) Details(text);
                    break;
                case "mark":
                    RefreshForeground();
                    ink.Draw((string)msg["shape"], (ArrayList)msg["bounds"], (ArrayList)msg["geometry"],
                        (Dictionary<string, object>)msg["style"], msg.ContainsKey("anchor") ? (string)msg["anchor"] : null);
                    break;
                case "action":
                    if (msg.ContainsKey("reply") && (bool)msg["reply"]) {
                        if (!Realtime) RememberTurn(true, input.Text);
                        if (!Realtime || !Cloud) RememberTurn(false, text);
                        SetReply(text); Speak(text);
                    }
                    var point = msg["point"] as ArrayList;
                    if (point != null) {
                        sawPoint = true;
                        buddy.Fly(new Point(Convert.ToDouble(point[0]), Convert.ToDouble(point[1])));
                    }
                    Record(text);
                    if (Realtime) buddy.Label("Live · " + text);
                    else if (!Guide || point != null || !sawPoint) buddy.Label(text);
                    break;
                case "storage_error": storageWarning = text; break;
                case "error":
                    LogBrain("请求失败");
                    if (recovery != null && msg.ContainsKey("recover")) recovery.Reason = (string)msg["recover"];
                    outcome = text; buddy.Label("执行失败", Buddy.State.Error); break;
                case "cancelled": outcome = "已取消"; break;
                case "result":
                    if (Memory && msg.ContainsKey("history")) {
                        history = new FollowUps((Dictionary<string, object>)msg["history"], mode.SelectedIndex);
                        RefreshHistory();
                        input.Clear();
                    }
                    string state = (string)msg["status"];
                    finished = state == "done" || state == "unverified" || state == "asked";
                    string result = state == "done" ? "已完成" : state == "asked" ? "等待答复" :
                        state == "unverified" ? "结果未验证" : state == "error" ? "出错" :
                        state == "stopped" ? "已停止" : state == "timeout" ? "已超时" : state;
                    outcome = (Realtime ? "Live" : Background ? "后台" : Drive ? "控制" : Guide ? "指导" : "预演") + " · " + result;
                    if (!String.IsNullOrWhiteSpace(text) && actions.LastOrDefault() != text) actions.Enqueue(text);
                    Details(String.Join("\n", actions));
                    Get<TextBox>("Details").ScrollToHome();
                    if (!Guide || !sawPoint) buddy.Label(outcome, state == "done" ? Buddy.State.Done :
                        finished ? Buddy.State.Waiting : Buddy.State.Error);
                    break;
            }
        }

        void Answer(bool allow)
        {
            if (token == null || worker == null) return;
            int choice = Get<ComboBox>("NewWindow").SelectedIndex;
            if (allow && Get<ComboBox>("NewWindow").IsVisible && choice < 0) {
                Status("请先选择目标");
                return;
            }
            string id = token;
            token = null;
            Visible("Consent", false);
            panel.Hide();
            if (allow && watchedWindow == IntPtr.Zero && (!Realtime || Drive)) {
                allow = previous != IntPtr.Zero && previous != handle &&
                    (GetForegroundWindow() == previous || (SetForegroundWindow(previous) && GetForegroundWindow() == previous));
            }
            try { worker.Send(new { id, allow, choice }); }
            catch (System.IO.IOException) { Stop(); }
        }

        void Stop()
        {
            Silence();
            if (worker == null || stopping) return;
            stopping = true;
            if (Realtime) speech.Dispose();
            if (automation != null) automation.Dispose();
            dismiss.TrySetResult(true);
            token = null;
            Visible("Consent", false);
            Status("正在停止并释放输入…");
            try { if ((recovery == null || !recovery.Waiting) && worker.Submitted) worker.Send(new { stop = true }); }
            catch (System.IO.IOException) { }
        }

        [STAThread]
        public static int Main(string[] args)
        {
            if (args.Length == 4 && args[0] == "--apply-update") return Updates.Apply(args);
            if (args.Length == 1 && args[0] == "--uia") return Automation.Run();
            bool test = args.Length == 1 && args[0] == "--smoke";
            bool first;
            using (var instance = new System.Threading.Mutex(true, @"Local\Freefall.Desktop", out first)) {
                if (!first) {
                    if (!test) MessageBox.Show("Freefall 已在运行，请从系统托盘打开。", "Freefall");
                    return 1;
                }
                var application = new Application { ShutdownMode = ShutdownMode.OnMainWindowClose };
                InstallTheme(application);
                var app = new App(test);
                return application.Run(app.panel);
            }
        }
    }
}
