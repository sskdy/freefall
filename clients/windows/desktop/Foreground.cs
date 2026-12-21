using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Windows.Threading;

namespace Freefall
{
    sealed partial class App
    {
        [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hwnd, out int pid);
        readonly DispatcherTimer foregroundTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(80) };
        IntPtr watchedWindow;
        int watchedPid;
        uint watchedThread;
        bool paused;

        string SharingLabel()
        {
            return (paused ? "操作已暂停，切回目标窗口继续" : sharingScope) + "  ·  停止共享";
        }

        void WatchWindow(object identity)
        {
            foregroundTimer.Stop();
            var target = identity as Dictionary<string, object>;
            watchedWindow = target == null ? IntPtr.Zero : new IntPtr(Convert.ToInt64(target["hwnd"]));
            if (target != null) {
                watchedPid = Convert.ToInt32(target["pid"]);
                watchedThread = Convert.ToUInt32(target["thread"]);
                foregroundTimer.Start();
            }
            RefreshForeground();
        }

        void RefreshForeground()
        {
            // The panel can temporarily own focus during confirmation or
            // while displaying a result. It never authorizes input itself.
            var current = GetForegroundWindow();
            bool away = false;
            if (watchedWindow != IntPtr.Zero) {
                int pid;
                if (GetWindowThreadProcessId(watchedWindow, out pid) != watchedThread || pid != watchedPid) {
                    ink.Clear();
                    away = true;
                } else away = current == handle ? paused : current != watchedWindow;
                if (worker == null && ink.Count == 0) foregroundTimer.Stop();
            }
            if (paused == away) return;
            paused = away;
            ink.Pause(away);
            buddy.Pause(away);
            if (sharing != null && sharingStop != null)
                sharingStop.Content = SharingLabel();
        }
    }
}
