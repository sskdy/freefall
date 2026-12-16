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
        const int HotKey = 0x312, Toggle = 1, Voice = 2;
        const uint CtrlAltOnce = 2 | 1 | 0x4000;

        readonly Window panel = Load("Panel.xaml");
        readonly Buddy buddy = new Buddy();
        readonly Ink ink = new Ink();
        readonly Dictation speech = new Dictation();
        readonly Forms.NotifyIcon tray = new Forms.NotifyIcon();
        readonly Queue<string> actions = new Queue<string>();
        readonly bool smoke;
        readonly IntPtr handle;
        readonly TextBox input;
        readonly ComboBox models, mode, recent;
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
        bool Demo { get { return models.Text.Trim() == demo; } }

        App(bool test)
        {
            smoke = test;
            input = Get<TextBox>("Task");
            models = Get<ComboBox>("Provider");
            mode = Get<ComboBox>("Mode");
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
            mode.SelectionChanged += delegate { Refresh(); };
            models.AddHandler(TextBox.TextChangedEvent, new TextChangedEventHandler((s, e) => {
                secret.Clear();
                Refresh();
            }));
            panel.PreviewKeyDown += (s, e) => {
                if (token != null && e.Key == Key.Y && !e.IsRepeat && Keyboard.Modifiers == ModifierKeys.None) {
                    armedToken = token;
                    e.Handled = true;
                }
                if (e.Key == Key.Escape) {
                    e.Handled = true;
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
                speech.Dispose();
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
                    Btn("Mic").ToolTip = "Ctrl + Alt + V · 开始或结束本地听写";
            }
            try
            {
                using (var catalog = new Worker(true))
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
                if (w.ToInt32() == Voice && worker == null) {
                    ShowPanel();
                    panel.Dispatcher.BeginInvoke(new Action(async () => await Dictate()));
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
            if (speech.Active) { speech.Dispose(); Refresh(); Status("听写已取消"); }
            panel.Hide();
        }

        void Refresh()
        {
            Visible("Hint", input.Text.Length == 0);
            Btn("Mic").Content = speech.Active ? "结束听写" : "听写";
            Btn("Start").Content = Live ? "请求控制" : Guide ? "开始指导" : Demo ? "试用演示  ↵" : "开始预演  ↵";
            secret.IsEnabled = !Demo;
            mode.IsEnabled = !Demo;
            if (Demo) mode.SelectedIndex = 0;
            Btn("Start").IsEnabled = ready && worker == null && !speech.Active &&
                (Demo || (!String.IsNullOrWhiteSpace(input.Text) && !String.IsNullOrWhiteSpace(models.Text)));
            Get<TextBlock>("Disclosure").Text = Demo
                ? "离线演示 · 截取鼠标所在屏幕，按预设步骤预演。无需密钥，不上传、不点击。"
                : models.Text + " · 将任务和鼠标所在屏幕的完整截图发给此模型。" +
                  (Live ? " 授权后可操作电脑。风险操作需按 Y 确认，连按两次 Esc 停止。" :
                   Guide ? " 只显示标注和说明。" : " 预演不会操作电脑。");
        }

        async Task Dictate()
        {
            if (worker != null) return;
            if (speech.Active) { speech.Stop(); return; }
            Status("正在本地听写 · 最长 45 秒，再按一次结束");
            var listening = speech.Listen(text => {
                input.AppendText(text);
                input.CaretIndex = input.Text.Length;
            }, msg => { Status(msg); Refresh(); });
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
            dismiss = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
            Details("");
            stopping = sawPoint = finished = false;
            outcome = null;
            home = panel.PointToScreen(new Point(32, 34));
            try
            {
                worker = new Worker(false);
                var request = new { text = Demo ? "Demo" : input.Text.Trim(), provider = models.Text.Trim(),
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
                case "confirm":
                    token = (string)msg["id"];
                    previous = GetForegroundWindow();
                    Get<TextBlock>("Prompt").Text = text;
                    Visible("Consent", true);
                    bool action = (bool)msg["action"];
                    // Mouse movement during a live command is always a takeover.
                    Btn("Allow").IsEnabled = !action;
                    Btn("Allow").Content = action ? "请按 Y 确认" : "仅允许这一次";
                    Status(action ? "按 Y 允许 · 移动鼠标会中断操作 · 60 秒后拒绝" : "等待授权 · 60 秒后自动拒绝");
                    ShowPanel();
                    Btn("Deny").Focus();
                    break;
                case "dismiss":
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
                case "error": outcome = text; break;
                case "cancelled": outcome = "已取消"; break;
                case "result":
                    string state = (string)msg["status"];
                    finished = state == "done" || state == "unverified" || state == "asked";
                    outcome = (Live ? "控制" : Guide ? "指导" : "预演") + " · " + state;
                    Details(String.Join("\n", actions.Concat(new[] { text })));
                    if (!Guide || !sawPoint) buddy.Label(outcome);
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
