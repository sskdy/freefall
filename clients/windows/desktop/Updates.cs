using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Controls;
using Microsoft.Win32;
using Map = System.Collections.Generic.Dictionary<string, object>;

[assembly: System.Reflection.AssemblyVersion(Freefall.Updates.Version)]

namespace Freefall
{
    static class Updates
    {
        internal const string Version = "0.2.7";
        const string Preferences = @"Software\Freefall\Updates";
        static readonly string Local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        internal static readonly string Root = Path.Combine(Local, "FreefallUpdates");
        internal static readonly string Client = Path.Combine(Local, @"FreefallWindows\bin\Freefall.exe");
        internal static bool Due(DateTime last, DateTime now)
        {
            return last > now || now - last >= TimeSpan.FromDays(1);
        }

        internal static bool ReserveCheck(bool automatic)
        {
            try {
                using (var key = Registry.CurrentUser.CreateSubKey(Preferences)) {
                    var now = DateTime.UtcNow;
                    long last = Convert.ToInt64(key.GetValue("LastCheckUtc", 0L));
                    if (automatic && !Due(new DateTime(last, DateTimeKind.Utc), now)) return false;
                    key.SetValue("LastCheckUtc", now.Ticks, RegistryValueKind.QWord);
                    return true;
                }
            } catch (Exception) { return !automatic; }
        }

        internal static void Clean(string folder)
        {
            // Only our own disposable files. Never follow a directory link.
            try {
                if (!Directory.Exists(folder) || (File.GetAttributes(folder) & FileAttributes.ReparsePoint) != 0) return;
                foreach (string pattern in new[] { "Freefall-Windows-*.msi", ".download-*.part", "Apply.exe" })
                    foreach (string file in Directory.EnumerateFiles(folder, pattern)) File.Delete(file);
                Directory.Delete(folder);
            } catch (IOException) { }
              catch (UnauthorizedAccessException) { }
        }

        internal static void CleanPrevious()
        {
            try {
                if (!Directory.Exists(Root)) return;
                foreach (string folder in Directory.EnumerateDirectories(Root)) {
                    Guid id;
                    if (Guid.TryParseExact(Path.GetFileName(folder), "N", out id) &&
                        Directory.GetLastWriteTimeUtc(folder) < DateTime.UtcNow.AddDays(-1)) Clean(folder);
                }
            } catch (IOException) { }
              catch (UnauthorizedAccessException) { }
        }

        [DllImport("kernel32.dll")]
        static extern IntPtr GetStdHandle(int which);
        [DllImport("kernel32.dll")]
        static extern bool GetNamedPipeServerProcessId(IntPtr pipe, out int pid);

        internal static void Launch(string folder, string version, string digest, bool install)
        {
            string helper = Path.Combine(folder, "Apply.exe");
            File.Copy(typeof(App).Assembly.Location, helper);
            using (var current = Process.GetCurrentProcess())
            using (var child = Process.Start(new ProcessStartInfo(helper,
                "--apply-update " + current.Id + " " + version + " " + digest) {
                    WorkingDirectory = folder, UseShellExecute = false, RedirectStandardOutput = true,
                    RedirectStandardInput = true
                })) {
                var ready = child.StandardOutput.ReadLineAsync();
                if (!ready.Wait(TimeSpan.FromSeconds(30)) || ready.Result != "ready")
                    throw new IOException("无法启动更新程序。");
                child.StandardInput.WriteLine(install ? "install" : "cancel");
                child.StandardInput.Close();
                if (!install && (!child.WaitForExit(5000) || child.ExitCode != 0))
                    throw new IOException("取消更新失败。");
            }
        }

        // The helper runs outside INSTALLFOLDER, so Windows Installer can replace the whole client.
        internal static int Apply(string[] args)
        {
            string folder = Path.GetDirectoryName(typeof(App).Assembly.Location);
            int pid, sender;
            Guid id;
            System.Version next;
            if (!string.Equals(Path.GetDirectoryName(folder), Root, StringComparison.OrdinalIgnoreCase) ||
                !Guid.TryParseExact(Path.GetFileName(folder), "N", out id) ||
                !int.TryParse(args[1], out pid) || !GetNamedPipeServerProcessId(GetStdHandle(-10), out sender) ||
                sender != pid || !System.Version.TryParse(args[2], out next) ||
                next.Build < 0 || next <= new System.Version(Version) || next.ToString(3) != args[2]) return 1;

            string msi = Path.Combine(folder, "Freefall-Windows-" + args[2] + "-x64.msi");
            bool exited = false, accepted = false;
            try {
                using (var parent = Process.GetProcessById(pid))
                using (var file = File.Open(msi, FileMode.Open, FileAccess.Read, FileShare.Read))
                using (var sha = SHA256.Create()) {
                    // Read this before signalling readiness: the client can exit immediately afterwards.
                    bool installed = string.Equals(parent.MainModule.FileName, Client, StringComparison.OrdinalIgnoreCase);
                    string hash = BitConverter.ToString(sha.ComputeHash(file)).Replace("-", "").ToLowerInvariant();
                    if (hash != args[3]) return 1;
                    Console.WriteLine("ready");
                    Console.Out.Flush();
                    if (Console.ReadLine() != "install") return 0;
                    if (!installed) return 1;
                    accepted = true;
                    if (!parent.WaitForExit(30000)) throw new IOException("Freefall 未能退出。");
                    exited = true;
                    using (var installer = Process.Start(new ProcessStartInfo(
                        Path.Combine(Environment.SystemDirectory, "msiexec.exe"),
                        "/i \"" + msi + "\" /passive /norestart") { UseShellExecute = false })) {
                        installer.WaitForExit();
                        if (installer.ExitCode == 3010) {
                            exited = false;
                            MessageBox.Show("更新已安装，请重启 Windows 后打开 Freefall。");
                        } else if (installer.ExitCode != 0) {
                            throw new IOException("Windows Installer 返回 " + installer.ExitCode);
                        }
                    }
                }
                return 0;
            } catch (Exception ex) {
                if (accepted) MessageBox.Show("安装失败，请从发布页手动安装。\n" + ex.Message, "Freefall");
                return 1;
            } finally {
                try { File.Delete(msi); } catch (Exception) { }
                if (exited && File.Exists(Client)) {
                    try { Process.Start(new ProcessStartInfo(Client) { WorkingDirectory = Path.GetDirectoryName(Client) }); }
                    catch (Exception) { MessageBox.Show("请从开始菜单重新打开 Freefall。"); }
                }
            }
        }
    }

    sealed partial class App
    {
        Process updateWorker;
        bool checkingUpdate, updateDialogOpen;

        void CancelUpdate()
        {
            try { if (updateWorker != null && !updateWorker.HasExited) updateWorker.Kill(); }
            catch (InvalidOperationException) { }
            catch (System.ComponentModel.Win32Exception) { }
        }

        async Task<Map> UpdateRequest(string extra, Action<int> progress)
        {
            using (var child = Process.Start(Worker.Python("freefall.desktop_update " + Updates.Version + extra))) {
                updateWorker = child;
                child.BeginErrorReadLine();
                var json = new JavaScriptSerializer();
                var timeout = Task.Delay(progress == null ? TimeSpan.FromSeconds(45) : TimeSpan.FromMinutes(10));
                Map result = null;
                try {
                    while (true) {
                        var line = child.StandardOutput.ReadLineAsync();
                        if (await Task.WhenAny(timeout, line) == timeout) throw new TimeoutException("连接 GitHub 超时。");
                        var text = await line;
                        if (text == null) break;
                        var item = json.Deserialize<Map>(text);
                        if (item.ContainsKey("progress")) progress((int)item["progress"]);
                        else result = item;
                    }
                    if (result == null) throw new IOException("更新服务未返回结果。");
                    string status = (string)result["status"];
                    if (status != "available" && status != "downloaded" && status != "up_to_date")
                        throw new IOException((string)result["message"]);
                    return result;
                } finally {
                    CancelUpdate();
                    updateWorker = null;
                }
            }
        }

        bool UpdateBusy { get { return !ready || worker != null || speech.Active || saving || setupOpen || libraryOpen; } }

        async void CheckUpdates(bool automatic)
        {
            if (smoke || closing) return;
            if (checkingUpdate || updateWorker != null || UpdateBusy) {
                if (!automatic) MessageBox.Show("正在执行任务或检查更新，请稍后再试。", "Freefall");
                return;
            }
            if (!Updates.ReserveCheck(automatic)) return;
            checkingUpdate = true;
            try {
                if (!automatic && settings != null) Notice("正在检查更新…");
                await Task.Run((Action)Updates.CleanPrevious);
                if (closing) return;
                Map result = await UpdateRequest("", null);
                if (closing) return;
                if ((string)result["status"] == "up_to_date") {
                    if (!automatic) MessageBox.Show(settings ?? panel, "当前已是最新版本 " + Updates.Version, "Freefall");
                    return;
                }
                if (UpdateBusy || (automatic && (settings != null || !panel.IsVisible))) {
                    tray.ShowBalloonTip(5000, "Freefall " + result["version"] + " 可用",
                        "请在托盘菜单中选择「检查更新」。", System.Windows.Forms.ToolTipIcon.Info);
                    return;
                }
                updateDialogOpen = true;
                ShowUpdate(result);
            } catch (Exception ex) {
                if (!automatic && !closing) MessageBox.Show(settings ?? panel, "检查更新失败\n" + ex.Message, "Freefall");
            } finally {
                if (!automatic && settings != null) Notice("");
                checkingUpdate = false;
                updateDialogOpen = false;
            }
        }

        void ShowUpdate(Map release)
        {
            var dialog = Load("Update.xaml");
            dialog.Owner = settings ?? panel;
            CaptureProtection.Register(dialog);
            var version = (string)release["version"];
            ((TextBlock)dialog.FindName("Headline")).Text = "更新 Freefall  " + Updates.Version + " → " + version;
            ((TextBlock)dialog.FindName("Notes")).Text = (string)release["notes"];
            var state = (TextBlock)dialog.FindName("State");
            var progress = (ProgressBar)dialog.FindName("Progress");
            var install = (Button)dialog.FindName("Install");
            var later = (Button)dialog.FindName("Later");
            bool handingOff = false;
            dialog.Closing += (s,e) => { if (handingOff) e.Cancel = true; };
            dialog.Closed += delegate { CancelUpdate(); };
            install.Click += async delegate {
                if (UpdateBusy) { state.Text = "请先结束当前任务。"; return; }
                if (!string.Equals(typeof(App).Assembly.Location, Updates.Client, StringComparison.OrdinalIgnoreCase)) {
                    state.Text = "请从开始菜单打开 MSI 安装版后更新。";
                    return;
                }
                install.IsEnabled = false;
                later.Content = "取消下载";
                progress.Visibility = Visibility.Visible;
                state.Text = "正在验证更新清单…";
                string folder = Path.Combine(Updates.Root, Guid.NewGuid().ToString("N"));
                bool started = false;
                try {
                    var result = await UpdateRequest(" " + version + " \"" + folder + "\"", n => {
                        progress.Value = n;
                        state.Text = "正在下载并校验  " + n + "%";
                    });
                    if (!dialog.IsVisible || closing) return;
                    if (UpdateBusy || (string)result["status"] != "downloaded" ||
                        !object.Equals(result["digest"], release["digest"]))
                        throw new IOException("任务状态或更新包已变化，请重新检查。");
                    handingOff = true;
                    later.IsEnabled = false;
                    state.Text = "正在准备安装…";
                    await Task.Run(() => Updates.Launch(folder, version, (string)result["digest"], true));
                    started = true;
                    handingOff = false;
                    dialog.Close();
                    if (settings != null) settings.Close();
                    panel.Close();
                } catch (Exception ex) {
                    handingOff = false;
                    if (dialog.IsVisible) {
                        state.Text = "无法更新，请稍后重试。\n" + ex.Message;
                        later.IsEnabled = install.IsEnabled = true;
                        later.Content = "关闭";
                    }
                } finally {
                    if (!started) Updates.Clean(folder);
                }
            };
            dialog.ShowDialog();
        }
    }
}
