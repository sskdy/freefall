using System;
using System.Collections.Generic;
using System.Threading.Tasks;
using System.Windows.Controls;
using Microsoft.Win32;

namespace Freefall
{
    // A retry always starts a new session and re-enters both consent gates.
    // Only final transcripts may survive. Tool IDs and plans expire on loss.
    sealed class Recovery
    {
        public const int Attempts = 3;
        public readonly List<object> Dialogue = new List<object>();
        public string Reason;
        public bool Waiting;
        int attempts;

        public int? Delay(bool transient, bool cancelled)
        {
            if (!transient || cancelled || attempts >= Attempts) return null;
            return 1 << attempts++;
        }

        public void Remember(bool user, string text)
        {
            if (String.IsNullOrWhiteSpace(text)) return;
            const int limit = 512;
            int length = Math.Min(limit, text.Length);
            if (Char.IsHighSurrogate(text[length-1])) length--;
            if (length == 0) return;
            if (Dialogue.Count == 6) Dialogue.RemoveAt(0);
            Dialogue.Add(new { role = user ? "user" : "agent", text = text.Substring(0,length) });
        }
    }

    sealed partial class App
    {
        Recovery recovery;
        TaskCompletionSource<bool> wake;

        void InitRecovery()
        {
            if (smoke) return;
            SystemEvents.PowerModeChanged += PowerChanged;
            panel.Closed += delegate { SystemEvents.PowerModeChanged -= PowerChanged; };
        }

        void PowerChanged(object sender, PowerModeChangedEventArgs e)
        {
            panel.Dispatcher.BeginInvoke(new Action(delegate {
                if (e.Mode == PowerModes.Resume) {
                    if (wake != null) wake.TrySetResult(true);
                    wake = null;
                }
                if (e.Mode != PowerModes.Suspend || closing || stopping || !Realtime || recovery == null) return;
                wake = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
                if (recovery.Waiting) return;
                recovery.Reason = "sleep";
                speech.Dispose();
                Silence();
                if (automation != null) automation.Dispose();
                if (worker.Submitted) worker.Send(new { stop = true });
            }));
        }

        async Task<int> RunRequest(object request, bool uia, object window)
        {
            var initial = (ComboBoxItem[])shared.Clone();
            for (;;) {
                int code = 1;
                try {
                    await worker.Submit(request);
                    if (stopping || recovery.Reason == "sleep") worker.Send(new { stop = true });
                    code = await worker.Read(Event, AutomationRequest);
                    if (worker.Submitted) recovery.Reason = "process"; // EOF without a matching end
                } catch (System.IO.IOException) {
                    if (!Realtime || writing) throw;
                    recovery.Reason = "process";
                }
                if (!Realtime || writing || stopping || closing || recovery.Reason == null) return code;
                int? seconds = recovery.Delay(true, stopping || closing);
                if (!seconds.HasValue) {
                    outcome = "Live 重连次数已用完，请检查网络和设备后重启。" + outcome;
                    return 1;
                }

                recovery.Waiting = true;
                worker.Dispose();
                if (automation != null) { automation.Dispose(); automation = null; }
                speech.Dispose();
                Silence();
                nativeStreaming = false;
                ink.Clear();
                token = armedToken = null;
                foreach (var id in new[] { "Consent", "OnAir", "JobProgress", "ReviewJob", "ResumeJob", "StopJob" })
                    Visible(id, false);
                tray.Text = "Freefall · Live 已中断";
                buddy.Hide();
                string reason = recovery.Reason == "microphone" ? "麦克风中断，请接回原设备" :
                    recovery.Reason == "sleep" ? "系统休眠" : recovery.Reason == "process" ? "后台进程退出" : "实时连接中断";
                Record(reason + "。请核对中断前可能已执行的操作，旧任务不会自动重放。");
                Status(reason + " · " + seconds.Value + " 秒后重连，按 Esc 取消");
                ShowPanel();
                if (await Task.WhenAny(Task.Delay(TimeSpan.FromSeconds(seconds.Value)), dismiss.Task) == dismiss.Task) return 1;
                if (wake != null) await Task.WhenAny(wake.Task, dismiss.Task);
                if (closing || stopping) return 1;
                worker = null;
                worker = new Worker(Worker.Request.Host);
                recovery.Waiting = false;
                recovery.Reason = null;
                shared = (ComboBoxItem[])initial.Clone();
                activeWindow = 0;
                outcome = speechError = null;
                sawPoint = finished = false;
                if (uia) automation = new AutomationBridge(ink, window, Background);
                Status("重新核验窗口和授权 · 旧操作不会重放");
                buddy.Show(home, "正在恢复 Live…");
            }
        }
    }
}
