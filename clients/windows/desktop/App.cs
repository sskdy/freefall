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
    sealed class App
    {
        [DllImport("user32.dll")] static extern bool RegisterHotKey(IntPtr hwnd, int id, uint modifiers, uint key);
        [DllImport("user32.dll")] static extern bool UnregisterHotKey(IntPtr hwnd, int id);
        [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr hwnd);
        [DllImport("user32.dll")] static extern bool SetWindowDisplayAffinity(IntPtr hwnd, uint affinity);
        [DllImport("user32.dll")] static extern short GetAsyncKeyState(int key);
        const int HotKey = 0x312, Toggle = 1, Voice = 2;
        const uint CtrlAltOnce = 2 | 1 | 0x4000;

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
        readonly CheckBox shareOne;
        bool listing, saving;
        readonly PasswordBox secret;
        Worker worker;
        TaskCompletionSource<bool> dismiss;
        string token, demo, outcome, armedToken;
        bool ready, closing, stopping, sawPoint, finished;
        IntPtr previous;
        Point home;

        public static Window Load(string resource)
        {
            using (var stream = typeof(App).Assembly.GetManifestResourceStream(resource))
                return (Window)XamlReader.Load(stream);
        }

        T Get<T>(string id) where T : class { return (T)panel.FindName(id); }
        Button Btn(string id) { return Get<Button>(id); }
        void Visible(string id, bool value) { Get<UIElement>(id).Visibility = value ? Visibility.Visible : Visibility.Collapsed; }
        void Status(string s) { Get<TextBlock>("Status").Text = s; }
        bool Live { get { return mode.SelectedIndex == 1; } }
        bool Guide { get { return mode.SelectedIndex == 2; } }
        bool Background { get { return mode.SelectedIndex == 3; } }
        bool Private { get { return shareOne.IsChecked == true; } }
        bool Demo { get { return models.Text.Trim() == demo; } }

        App(bool test)
        {
            smoke = test;
            input = Get<TextBox>("Task");
            models = Get<ComboBox>("Provider");
            mode = Get<ComboBox>("Mode");
            shareOne = Get<CheckBox>("Private");
            speech.Level += value => Get<ProgressBar>("Volume").Value = value;
            release.Tick += delegate {
                if (Held()) return;
                release.Stop();
                speech.Stop(true);
            };
            Get<CheckBox>("Speak").Unchecked += delegate { Silence(); };
            windows = Get<ComboBox>("Windows");
            shareOne.Checked += async delegate { await ListWindows(); };
            shareOne.Unchecked += delegate { windows.Items.Clear(); Refresh(); };
            windows.SelectionChanged += delegate { Refresh(); };
            Btn("Reload").Click += async delegate { await ListWindows(); };
            recent = Get<ComboBox>("Recent");
            recent.Items.Add("最近的任务 · 仅本次打开期间");
            recent.SelectedIndex = 0;
            recent.SelectionChanged += delegate {
                if (recent.SelectedIndex <= 0) return;
                input.Text = (string)recent.SelectedItem;
                recent.SelectedIndex = 0;
                mode.SelectedIndex = 0;
                input.Focus();
                input.SelectAll();
            };
            secret = Get<PasswordBox>("Secret");
            Btn("Save").Click += async delegate { await Credential(false); };
            Btn("Forget").Click += async delegate { await Credential(true); };
            secret.PasswordChanged += delegate { Btn("Save").IsEnabled = secret.SecurePassword.Length > 0; };
            Btn("Save").IsEnabled = false;
            handle = new WindowInteropHelper(panel).EnsureHandle();
            SetWindowDisplayAffinity(handle, Buddy.ExcludeFromCapture);
            panel.MaxHeight = SystemParameters.WorkArea.Height;
            Get<DockPanel>("Header").MouseLeftButtonDown += (s, e) => panel.DragMove();
            Btn("Quit").Click += delegate { panel.Close(); };
            Btn("Hide").Click += delegate { Collapse(); };
            Btn("Start").Click += async delegate { await Start(); };
            Btn("Stop").Click += delegate { Stop(); };
            Btn("Allow").Click += delegate { Answer(true); };
            Btn("Deny").Click += delegate { Answer(false); };
            Btn("Mic").Click += async delegate { await Dictate(); };
            input.TextChanged += delegate { Refresh(); };
            input.KeyDown += async (s, e) => {
                if (e.Key == Key.Enter && Keyboard.Modifiers == ModifierKeys.None) {
                    e.Handled = true;
                    await Start();
                }
            };
            mode.SelectionChanged += delegate {
                if (Background) shareOne.IsChecked = true;
                Refresh();
            };
            models.AddHandler(TextBox.TextChangedEvent, new TextChangedEventHandler((s, e) => {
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
                UnregisterHotKey(handle, Toggle);
                UnregisterHotKey(handle, Voice);
                tray.Dispose();
                release.Stop();
                speech.Dispose();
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
                tray.Icon = System.Drawing.SystemIcons.Application;
                tray.Text = "Freefall";
                tray.Visible = true;
                tray.MouseClick += (s, e) => { if (e.Button == Forms.MouseButtons.Left) ShowPanel(); };
                var menu = new Forms.ContextMenuStrip();
                menu.Items.Add("打开 Freefall", null, (s, e) => ShowPanel());
                menu.Items.Add("停止任务", null, (s, e) => Stop());
                menu.Items.Add("退出", null, (s, e) => panel.Close());
                tray.ContextMenuStrip = menu;
                HwndSource.FromHwnd(handle).AddHook(WindowMessage);
                if (!RegisterHotKey(handle, Toggle, CtrlAltOnce, (uint)KeyInterop.VirtualKeyFromKey(Key.Space)))
                    Get<TextBlock>("Shortcut").Text = "快捷键被占用 · 请用托盘";
                if (RegisterHotKey(handle, Voice, CtrlAltOnce, (uint)KeyInterop.VirtualKeyFromKey(Key.V)))
                    Btn("Mic").ToolTip = "按住 Ctrl + Alt + V 说话 · 松开后核对文字";
            }
            try
            {
                using (var catalog = new Worker(Worker.Request.Models))
                {
                    int code = await catalog.Read(msg => {
                        if ((string)msg["type"] != "models") throw new InvalidOperationException((string)msg["text"]);
                        foreach (string spec in (IEnumerable)msg["options"]) models.Items.Add(spec);
                    });
                    if (code != 0 || models.Items.Count == 0) throw new InvalidOperationException("无法加载模型，请检查项目环境。");
                }
                if (closing) return;
                demo = (string)models.Items[0];
                models.SelectedIndex = 0;
                ready = true;
                Refresh();
                Status("就绪 · 可直接试用离线演示");
                input.Focus();
                if (smoke) await Start();
            }
            catch (Exception e) {
                Status(e.Message);
                if (smoke) Application.Current.Shutdown(2);
            }
        }

        IntPtr WindowMessage(IntPtr hwnd, int message, IntPtr w, IntPtr l, ref bool handled)
        {
            if (message == HotKey) {
                handled = true;
                if (w.ToInt32() == Voice) {
                    Silence();
                    if (worker == null && !speech.Active) {
                        ShowPanel();
                        panel.Dispatcher.BeginInvoke(new Action(async () => await Dictate(true)));
                    }
                }
                else if (panel.IsActive && worker == null) Collapse();
                else ShowPanel();
            }
            return IntPtr.Zero;
        }

        void ShowPanel()
        {
            panel.Show();
            panel.Activate();
            if (worker == null) input.Focus();
        }

        void Collapse()
        {
            release.Stop();
            if (speech.Active) { speech.Dispose(); Refresh(); Status("听写已取消"); }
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
                    var data = new { credential = forget ? "forget" : "save", provider = models.Text.Trim(),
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

        void Refresh()
        {
            Visible("Hint", input.Text.Length == 0);
            Visible("Volume", speech.Active);
            Btn("Mic").Content = speech.Active ? "结束听写" : "听写";
            Btn("Start").Content = Background ? "后台执行" : Live ? "请求控制" : Guide ? "开始指导" : Demo ? "试用演示  ↵" : "开始预演  ↵";
            bool editable = !saving && !speech.Active;
            models.IsEnabled = editable;
            secret.IsEnabled = !Demo && editable;
            Get<DockPanel>("Vault").IsEnabled = !Demo && editable;
            mode.IsEnabled = !Demo && editable;
            Get<CheckBox>("AutoSend").IsEnabled = !Demo && editable;
            windows.IsEnabled = editable;
            recent.IsEnabled = editable;
            if (Demo) mode.SelectedIndex = 0;
            shareOne.IsEnabled = !Background && editable;
            Visible("Picker", Private);
            Btn("Reload").IsEnabled = !listing && editable;
            Btn("Start").IsEnabled = ready && worker == null && !speech.Active && !listing && !saving &&
                (!Private || (!Live && windows.SelectedItem != null)) &&
                (Demo || (!String.IsNullOrWhiteSpace(input.Text) && !String.IsNullOrWhiteSpace(models.Text)));
            string scope = Private ? "所选窗口（请保持位置和尺寸）" : "鼠标所在的整个屏幕";
            Get<TextBlock>("Disclosure").Text = Live && Private ? "单窗口共享不允许全局控制。请选后台、预演或指导模式。" :
                Demo ? "离线演示 · 截取" + scope + "，按预设步骤预演。无需密钥，不上传、不点击。"
                : models.Text + " · 将任务与" + scope + "的截图发给此模型。" +
                  (Background ? " 只在所选窗口操作标准控件。连按两次 Esc 停止。" :
                   Live ? " 授权后可操作电脑。风险操作需按 Y 确认，连按两次 Esc 停止。" :
                   Guide ? " 只显示标注和说明。" : " 预演不会操作电脑。");
        }

        static bool Held()
        {
            return GetAsyncKeyState((int)Forms.Keys.V) < 0 &&
                   GetAsyncKeyState((int)Forms.Keys.ControlKey) < 0 &&
                   GetAsyncKeyState((int)Forms.Keys.Menu) < 0;
        }

        void Silence()
        {
            if (speaker != null) speaker.SpeakAsyncCancelAll();
        }

        void Speak(string text)
        {
            if (Get<CheckBox>("Speak").IsChecked != true || String.IsNullOrWhiteSpace(text)) return;
            if (spokenChars + text.Length > ReplyBudget) return;
            try {
                if (speaker == null) speaker = new SpeechSynthesizer();
                spokenChars += text.Length;
                speaker.SpeakAsync(text);
            }
            catch (Exception e) {
                Get<CheckBox>("Speak").IsChecked = false;
                Status("无法启用系统朗读 · " + e.Message);
            }
        }

        async Task Dictate(bool hold = false)
        {
            if (worker != null || closing || !ready || listing || saving) return;
            Silence();
            if (speech.Active) { speech.Stop(); return; }
            Status(hold ? "按住说话 · 松开后核对文字" : "正在本地听写 · 最长 45 秒，再按一次结束");
            if (hold) release.Start();
            var voice = new VoiceRequest(hold && !Demo && Get<CheckBox>("AutoSend").IsChecked == true, input.Text);
            Get<ProgressBar>("Volume").Value = 0;
            var listening = speech.Listen(text => {
                voice.Append(text);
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

        async Task Start()
        {
            if (!Btn("Start").IsEnabled || worker != null) return;
            if (smoke && (!Demo || Live)) { Application.Current.Shutdown(3); return; }
            actions.Clear();
            Silence();
            spokenChars = 0;
            dismiss = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
            Details("");
            stopping = sawPoint = finished = false;
            outcome = null;
            home = panel.PointToScreen(new Point(32, 34));
            try
            {
                worker = new Worker();
                var request = new { text = Demo ? "Demo" : input.Text.Trim(), provider = models.Text.Trim(),
                                    @private = Private, window = Private ? ((ComboBoxItem)windows.SelectedItem).Tag : null,
                                    background = Background,
                                    saved = !Demo && Get<CheckBox>("Saved").IsChecked == true,
                                    key = secret.Password, live = Live, guide = Guide };
                if (!Demo) {
                    const int historyLimit = 10;
                    int existing = recent.Items.IndexOf(request.text);
                    if (existing > 0) recent.Items.RemoveAt(existing);
                    recent.Items.Insert(1, request.text);
                    if (recent.Items.Count > historyLimit + 1) recent.Items.RemoveAt(recent.Items.Count - 1);
                    Visible("Recent", true);
                }
                secret.Clear();
                Visible("Editor", false);
                Visible("Stop", true);
                Status("正在启动…");
                panel.Hide();
                buddy.Show(home, "正在准备…");
                buddy.Label("正在分析…", Buddy.State.Thinking);
                await worker.Submit(request);
                if (stopping) worker.Send(new { stop = true });
                int code = await worker.Read(Event);
                if (outcome == null) outcome = "任务未完成 · " + (code == 0 ? "没有结果" : "请检查模型和环境");
                if (smoke && buddy.Visible) SmokeInk();
                if ((ink.Visible || sawPoint) && !stopping)
                    await Task.WhenAny(Task.Delay(Guide ? 5500 : 850), dismiss.Task);
                if (smoke) Application.Current.Shutdown(code == 0 && sawPoint && finished && buddy.Visible && ink.Visible ? 0 : 4);
            }
            catch (Exception e) {
                outcome = e.Message;
                if (smoke) Application.Current.Shutdown(5);
            }
            finally
            {
                if (worker != null) worker.Dispose();
                worker = null;
                buddy.Hide();
                ink.Clear();
                token = null;
                Visible("Consent", false);
                Visible("Stop", false);
                Visible("Editor", true);
                mode.SelectedIndex = 0;
                Refresh();
                Status(stopping ? "任务已停止" : outcome);
                if (closing) panel.Close();
                else if (!smoke) ShowPanel();
            }
        }

        void SmokeInk()
        {
            var monitor = Forms.Screen.FromHandle(handle).Bounds;
            var bounds = new ArrayList { monitor.Left, monitor.Top, monitor.Width, monitor.Height };
            int x = monitor.Width / 2, y = monitor.Height / 2;
            ink.Draw("circle", bounds, new ArrayList { x, y, 48, 48 });
            ink.Draw("arrow", bounds, new ArrayList { x - 120, y - 120, x - 36, y - 36 });
            ink.Draw("highlight", bounds, new ArrayList { x - 68, y - 68, 136, 136 });
        }

        void Event(Dictionary<string, object> msg)
        {
            if (stopping) return;
            string text = msg.ContainsKey("text") ? (string)msg["text"] : "";
            switch ((string)msg["type"])
            {
                case "target":
                    var target = (ArrayList)msg["point"];
                    buddy.Fly(new Point(Convert.ToDouble(target[0]), Convert.ToDouble(target[1])));
                    break;
                case "confirm":
                    buddy.Label("等待你确认", Buddy.State.Waiting);
                    Silence();
                    token = (string)msg["id"];
                    previous = GetForegroundWindow();
                    Get<TextBlock>("Prompt").Text = Background ? windows.Text + "\n" + text : text;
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
                    ink.Draw((string)msg["shape"], (ArrayList)msg["bounds"], (ArrayList)msg["geometry"]);
                    break;
                case "action":
                    if (msg.ContainsKey("reply") && (bool)msg["reply"]) Speak(text);
                    var point = msg["point"] as ArrayList;
                    if (point != null) {
                        sawPoint = true;
                        buddy.Fly(new Point(Convert.ToDouble(point[0]), Convert.ToDouble(point[1])));
                    }
                    if (actions.Count == 40) actions.Dequeue();
                    actions.Enqueue(text);
                    Details(String.Join("\n", actions));
                    if (!Guide || point != null || !sawPoint) buddy.Label(text);
                    break;
                case "error": outcome = text; buddy.Label("执行失败", Buddy.State.Error); break;
                case "cancelled": outcome = "已取消"; break;
                case "result":
                    string state = (string)msg["status"];
                    finished = state == "done" || state == "unverified" || state == "asked";
                    string result = state == "done" ? "已完成" : state == "asked" ? "等待答复" :
                        state == "unverified" ? "结果未验证" : state == "error" ? "出错" :
                        state == "stopped" ? "已停止" : state == "timeout" ? "已超时" : state;
                    outcome = (Background ? "后台" : Live ? "控制" : Guide ? "指导" : "预演") + " · " + result;
                    Details(String.Join("\n", actions.Concat(new[] { text })));
                    if (!Guide || !sawPoint) buddy.Label(outcome, state == "done" ? Buddy.State.Done :
                        finished ? Buddy.State.Waiting : Buddy.State.Error);
                    break;
            }
        }

        void Answer(bool allow)
        {
            if (token == null || worker == null) return;
            string id = token;
            token = null;
            Visible("Consent", false);
            panel.Hide();
            if (allow) {
                allow = previous != IntPtr.Zero && previous != handle &&
                    (GetForegroundWindow() == previous || (SetForegroundWindow(previous) && GetForegroundWindow() == previous));
            }
            try { worker.Send(new { id, allow }); }
            catch (System.IO.IOException) { Stop(); }
        }

        void Stop()
        {
            Silence();
            if (worker == null || stopping) return;
            stopping = true;
            dismiss.TrySetResult(true);
            token = null;
            Visible("Consent", false);
            Status("正在停止并释放输入…");
            try { if (worker.Submitted) worker.Send(new { stop = true }); }
            catch (System.IO.IOException) { }
        }

        [STAThread]
        public static int Main(string[] args)
        {
            bool first;
            using (var instance = new System.Threading.Mutex(true, @"Local\Freefall.Desktop", out first)) {
                if (!first) {
                    MessageBox.Show("Freefall 已在运行，请从系统托盘打开。", "Freefall");
                    return 1;
                }
                var application = new Application { ShutdownMode = ShutdownMode.OnMainWindowClose };
                var app = new App(args.Length == 1 && args[0] == "--smoke");
                return application.Run(app.panel);
            }
        }
    }
}
