using System;
using System.Diagnostics;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Runtime.InteropServices;

namespace Freefall
{
    sealed class Buddy
    {
        const int GwlExStyle = -20, Transparent = 0x20, NoActivate = 0x08000000;
        public const uint ExcludeFromCapture = 0x11;
        const uint NoSize = 1, NoZOrder = 4, NoFocus = 16;
        [DllImport("user32.dll")] static extern int GetWindowLong(IntPtr hwnd, int index);
        [DllImport("user32.dll")] static extern int SetWindowLong(IntPtr hwnd, int index, int value);
        [DllImport("user32.dll")] static extern bool SetWindowDisplayAffinity(IntPtr hwnd, uint affinity);
        [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr hwnd, IntPtr after, int x, int y, int w, int h, uint flags);

        readonly Window window = App.Load("Buddy.xaml");
        readonly Stopwatch flight = new Stopwatch();
        readonly IntPtr handle;
        readonly System.Windows.Shapes.Path drop;
        readonly Brush working;
        bool excluded;
        public bool Enabled = true;
        public double Speed = 1;
        public static bool Privacy(Window window, bool exclude)
        {
            return SetWindowDisplayAffinity(new WindowInteropHelper(window).Handle, exclude ? ExcludeFromCapture : 0);
        }
        public void Configure(DesktopOptions prefs)
        {
            Hide();
            Enabled = prefs.Buddy;
            Speed = prefs.Speed;
            excluded = Privacy(window, prefs.Exclude);
        }
        Point position, start, goal;
        double duration;
        const double Tip = 9; // canvas margin plus the drop's hotspot

        public static bool Prepare(Window window)
        {
            IntPtr handle = new WindowInteropHelper(window).EnsureHandle();
            int flags = GetWindowLong(handle, GwlExStyle);
            SetWindowLong(handle, GwlExStyle, flags | Transparent | NoActivate);
            return SetWindowDisplayAffinity(handle, ExcludeFromCapture);
        }

        public static void Place(Window window, double[] bounds)
        {
            SetWindowPos(new WindowInteropHelper(window).Handle, IntPtr.Zero, (int)bounds[0], (int)bounds[1],
                (int)bounds[2], (int)bounds[3], NoZOrder | NoFocus);
        }

        public bool Visible { get { return window.IsVisible; } }

        public Buddy()
        {
            excluded = Prepare(window);
            drop = (System.Windows.Shapes.Path)window.FindName("Drop");
            working = drop.Fill;
            handle = new WindowInteropHelper(window).Handle;
            var pulse = (FrameworkElement)window.FindName("Pulse");
            var cycle = TimeSpan.FromSeconds(1.1);
            pulse.BeginAnimation(UIElement.OpacityProperty, new DoubleAnimation(.55, 0, cycle) { RepeatBehavior = RepeatBehavior.Forever });
            foreach (var axis in new[] { ScaleTransform.ScaleXProperty, ScaleTransform.ScaleYProperty })
                pulse.RenderTransform.BeginAnimation(axis, new DoubleAnimation(.55, 1.45, cycle) { RepeatBehavior = RepeatBehavior.Forever });
        }

        public void Show(Point at, string label)
        {
            // If Windows cannot exclude the overlay, keep the planner's view clean.
            if (!Enabled || !excluded) return;
            position = at;
            window.Show();
            Move();
            Label(label);
        }

        public enum State { Working, Thinking, Waiting, Done, Error }
        public void Label(string text, State state = State.Working)
        {
            drop.Fill = state == State.Waiting ? Brushes.DarkOrange :
                        state == State.Thinking ? Brushes.CornflowerBlue :
                        state == State.Done ? Brushes.MediumSeaGreen :
                        state == State.Error ? Brushes.Crimson : working;
            ((System.Windows.Shapes.Ellipse)window.FindName("Pulse")).Fill = drop.Fill;
            ((TextBlock)window.FindName("Label")).Text = text;
        }

        public void Fly(Point target)
        {
            if (!window.IsVisible || position == target || (flight.IsRunning && goal == target)) return;
            start = position;
            goal = target;
            duration = SystemParameters.ClientAreaAnimation ? Math.Min(.55, .16 + (goal - start).Length / 4200) / Speed : 0;
            CompositionTarget.Rendering -= Tick;
            CompositionTarget.Rendering += Tick;
            flight.Restart();
        }

        void Tick(object sender, EventArgs e)
        {
            double t = duration == 0 ? 1 : Math.Min(1, flight.Elapsed.TotalSeconds / duration);
            double ease = 1 - Math.Pow(1 - t, 3);
            position = start + (goal - start) * ease;
            position.Y -= Math.Min(55, (goal - start).Length * .09) * Math.Sin(Math.PI * ease);
            Move();
            if (t >= 1) EndFlight();
        }

        void Move()
        {
            // OS events are physical pixels, including negative monitor origins.
            var scale = PresentationSource.FromVisual(window).CompositionTarget.TransformToDevice;
            SetWindowPos(handle, IntPtr.Zero, (int)Math.Round(position.X - Tip * scale.M11),
                (int)Math.Round(position.Y - Tip * scale.M22), 0, 0, NoSize | NoZOrder | NoFocus);
        }

        void EndFlight()
        {
            CompositionTarget.Rendering -= Tick;
            flight.Stop();
        }

        public void Hide()
        {
            EndFlight();
            window.Hide();
        }
    }
}
