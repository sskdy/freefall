using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Interop;

namespace Freefall
{
    // UI thread only. Overlays apply their individual preferences in Configure.
    static class CaptureProtection
    {
        const uint ExcludeFromCapture = 0x11;
        static readonly HashSet<Window> windows = new HashSet<Window>();
        static bool enabled = true;

        [DllImport("user32.dll")]
        static extern bool SetWindowDisplayAffinity(IntPtr hwnd, uint affinity);

        public static bool Apply(Window window, bool protect)
        {
            return SetWindowDisplayAffinity(new WindowInteropHelper(window).EnsureHandle(),
                protect ? ExcludeFromCapture : 0);
        }

        public static void Register(Window window)
        {
            if (windows.Add(window))
                window.Closed += delegate { windows.Remove(window); };
            Apply(window, enabled);
        }

        public static void Configure(bool protect)
        {
            enabled = protect;
            foreach (var window in windows) Apply(window, enabled);
        }
    }
}
