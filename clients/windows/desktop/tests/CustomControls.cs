using System;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Automation;
using System.Windows.Automation.Peers;
using System.Windows.Interop;

// A third-party style control can advertise a standard pattern without a
// standard ControlType. This executable is built only by the Windows tests.
sealed class CustomButton : Button
{
    protected override AutomationPeer OnCreateAutomationPeer() { return new Peer(this); }
    sealed class Peer : ButtonAutomationPeer
    {
        public Peer(Button button) : base(button) { }
        protected override AutomationControlType GetAutomationControlTypeCore() { return AutomationControlType.Custom; }
    }
}

sealed class CustomField : TextBox
{
    protected override AutomationPeer OnCreateAutomationPeer() { return new Peer(this); }
    sealed class Peer : TextBoxAutomationPeer
    {
        public Peer(TextBox field) : base(field) { }
        protected override AutomationControlType GetAutomationControlTypeCore() { return AutomationControlType.Custom; }
    }
}

static class Fixture
{
    // Host a real RichEdit in another process. UIA discovery and Win32
    // message marshalling should see the same target as a desktop task.
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode)]
    static extern IntPtr LoadLibrary(string name);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    static extern IntPtr CreateWindowEx(int ex, string cls, string text, int style,
        int x, int y, int width, int height, IntPtr owner, IntPtr menu, IntPtr module, IntPtr param);

    [STAThread]
    public static void Main()
    {
        var window = new Window { Title = "Fixture", Width = 360, Height = 250, ShowActivated = false };
        var panel = new StackPanel { Margin = new Thickness(15) };
        var button = new CustomButton { Content = "Apply" };
        var field = new CustomField { Text = "private-original" };
        var readOnly = new CustomField { IsReadOnly = true };
        AutomationProperties.SetName(field, "Destination");
        AutomationProperties.SetName(readOnly, "Locked");
        panel.Children.Add(button);
        panel.Children.Add(field);
        panel.Children.Add(readOnly);
        window.Content = panel;
        button.Click += delegate { window.Title = "Applied"; };
        field.TextChanged += delegate { window.Title = field.Text; };
        window.ContentRendered += delegate {
            IntPtr root = new WindowInteropHelper(window).Handle;
            if (LoadLibrary("Msftedit.dll") == IntPtr.Zero ||
                CreateWindowEx(0, "RICHEDIT50W", "Hello 世界", 0x50000000, 14, 130, 210, 28,
                    root, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero) == IntPtr.Zero)
                throw new InvalidOperationException("Missing test editor");
            Console.WriteLine(root.ToInt64());
            Console.Out.Flush();
        };
        new Application().Run(window);
    }
}
