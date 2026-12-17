using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using Microsoft.Win32;
using Map = System.Collections.Generic.Dictionary<string, object>;

namespace Freefall
{
    sealed partial class App
    {
        const string SetupKey = @"Software\Freefall\Setup";
        bool setupOpen;
        Window setupDialog;

        static int SetupStep()
        {
            try {
                using (var key = Registry.CurrentUser.OpenSubKey(SetupKey))
                    return key == null ? 0 : (int)key.GetValue("Step", 0);
            } catch (Exception) { return 0; }
        }

        static bool SetupComplete() { return SetupStep() == -1; }

        void SaveStep(int step)
        {
            if (smoke) return;
            try {
                using (var key = Registry.CurrentUser.CreateSubKey(SetupKey)) key.SetValue("Step", step);
            } catch (Exception) { Status("无法保存引导进度"); }
        }

        async Task<string> Diagnose(Window wizard, string probe)
        {
            var rows = new List<string>();
            using (var child = new Worker()) {
                await child.Submit(new { diagnose = probe });
                var read = child.Read(msg => {
                    if ((string)msg["type"] != "health") throw new InvalidOperationException((string)msg["text"]);
                    foreach (Map row in (IEnumerable)msg["checks"])
                        rows.Add(((bool)row["ok"] ? "✓  " : "！ ") + row["label"] + "  ·  " + row["text"]);
                });
                if (await Task.WhenAny(read, Task.Delay(TimeSpan.FromSeconds(10))) != read) {
                    child.AbortProbe();
                    try { await read; } catch (Exception) { }
                    throw new TimeoutException("诊断超时，请检查设备或重新启动");
                }
                if (await read != 0 || rows.Count == 0) throw new InvalidOperationException("诊断进程未完成");
            }
            if (probe == "local" && wizard.IsVisible) {
                bool ok = false;
                try {
                    var id = Automation.Identity(new WindowInteropHelper(wizard).Handle, true);
                    using (var helper = new AutomationBridge(null, id, false)) {
                        var result = await helper.Request(new Map { { "op", "probe" } });
                        ok = (bool)result["ok"];
                    }
                } catch (Exception) { }
                rows.Add(ok ? "✓  UI Automation  ·  可读取本机测试窗口" : "！ UI Automation  ·  无法读取测试窗口");
            }
            return String.Join("\n", rows);
        }

        void ShowSetup()
        {
            if (setupOpen || settings != null || libraryOpen || worker != null || speech.Active || closing) return;
            setupOpen = true;
            bool demoRequested = false;
            try {
                var wizard = setupDialog = Load("Setup.xaml");
                wizard.Owner = panel;
                wizard.MaxHeight = SystemParameters.WorkArea.Height;
                SetWindowDisplayAffinity(new WindowInteropHelper(wizard).EnsureHandle(), Buddy.ExcludeFromCapture);
                var steps = (TabControl)wizard.FindName("Steps");
                var report = (TextBlock)wizard.FindName("Report");
                var message = (TextBlock)wizard.FindName("Message");
                Func<string,Button> button = id => (Button)wizard.FindName(id);
                int index = smoke ? 0 : SetupStep();
                bool completed = index == -1;
                steps.SelectedIndex = index >= 0 && index < steps.Items.Count ? index : 0;
                Action update = delegate {
                    int step = steps.SelectedIndex;
                    if (!completed) SaveStep(step);
                    ((TextBlock)wizard.FindName("Number")).Text = (step+1) + " / " + steps.Items.Count;
                    button("Back").IsEnabled = step > 0;
                    button("Next").Content = step == steps.Items.Count-1 ? "完成" : "下一步";
                    ((TextBlock)wizard.FindName("Current")).Text = "规划模型  ·  " + models.Text + "\nLive  ·  " +
                        (Field("LiveModel") == "" ? "本机听写" : Field("LiveModel"));
                    ((TextBlock)wizard.FindName("VoiceSummary")).Text =
                        ((ComboBoxItem)Box("SpeechEngine").SelectedItem).Content + "  " + localModel;
                    string[] labels = { "打开面板", "按住说话", "停止任务" };
                    ((TextBlock)wizard.FindName("Bindings")).Text = String.Join("\n", options.Keys.Select((key,i) =>
                        labels[i] + "  ·  " + key + (bindings.Contains(key) ? "" : "  ·  未注册，请重新选择")));
                };
                steps.SelectionChanged += (s,e) => { if (e.Source == steps) update(); };
                button("Back").Click += delegate { steps.SelectedIndex--; };
                button("Next").Click += delegate {
                    if (steps.SelectedIndex < steps.Items.Count-1) steps.SelectedIndex++;
                    else { SaveStep(-1); wizard.Close(); }
                };
                button("Skip").Click += delegate { if (ready) SaveStep(-1); wizard.Close(); };
                button("Demo").IsEnabled = ready && !listing && !saving && !Private && !LocalOnly &&
                    secret.SecurePassword.Length == 0 && input.Text.Length == 0;
                if (!button("Demo").IsEnabled)
                    button("Demo").Content = "请在主面板清空草稿并核对共享设置后预演";
                button("Demo").Click += delegate { demoRequested = true; SaveStep(-1); wizard.Close(); };
                var links = new Dictionary<string,int> { {"Planner",2}, {"Realtime",2}, {"Voice",3}, {"Offline",4}, {"Keys",1} };
                foreach (var link in links) {
                    button(link.Key).IsEnabled = ready;
                    button(link.Key).Click += delegate { ShowSettings(link.Value); update(); };
                }
                button("Privacy").Click += delegate {
                    try { Process.Start(new ProcessStartInfo("ms-settings:privacy-microphone") { UseShellExecute = true }); }
                    catch (Exception) { message.Text = "请从 Windows 设置打开隐私和安全性 → 麦克风"; }
                };
                Func<string,Task> probe = async kind => {
                    var buttons = new[] { button("Refresh"), button("Capture"), button("Input") };
                    foreach (var b in buttons) b.IsEnabled = false;
                    message.Text = "检查中…";
                    try {
                        string result = await Diagnose(wizard, kind);
                        if (kind == "local") { report.Text = result; message.Text = "本地检查完成"; }
                        else message.Text = result;
                    } catch (Exception ex) {
                        if (kind == "local") report.Text = "请检查项目 .venv、.env 格式或重新安装客户端。";
                        message.Text = ex.Message;
                    } finally { foreach (var b in buttons) b.IsEnabled = true; }
                };
                button("Refresh").Click += async delegate { await probe("local"); };
                button("Capture").Click += async delegate { await probe("capture"); };
                button("Input").Click += async delegate { await probe("input"); };
                wizard.Loaded += async delegate {
                    await probe("local");
                    if (smoke) {
                        for (int i=1; i<steps.Items.Count; i++) steps.SelectedIndex = i;
                        wizard.Close();
                    }
                };
                update();
                wizard.ShowDialog();
                if (smoke && !report.Text.Contains("✓  UI Automation"))
                    throw new InvalidOperationException(report.Text + message.Text);
            } catch (Exception ex) { if (smoke) throw; Status(ex.Message); }
            finally { setupDialog = null; setupOpen = false; }
            if (demoRequested && !closing) RunDemo();
        }

        async void RunDemo()
        {
            string previousModel = models.Text;
            SelectedMode = Mode.Preview;
            models.SelectedItem = demo;
            try { await Start(); }
            finally { models.Text = previousModel; Refresh(); }
        }
    }
}
