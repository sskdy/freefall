using System;
using System.Collections;
using System.Linq;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Shapes;

namespace Freefall
{
    // One reusable click-through surface on the captured monitor. The brain
    // validates drawing capabilities and budgets before emitting a mark.
    sealed class Ink
    {
        readonly Canvas canvas = new Canvas();
        readonly Window surface;
        readonly bool excluded;
        public bool Visible { get { return surface.IsVisible; } }

        public Ink()
        {
            surface = new Window {
                WindowStyle = WindowStyle.None, AllowsTransparency = true, Background = Brushes.Transparent,
                ResizeMode = ResizeMode.NoResize, Topmost = true, Focusable = false, ShowActivated = false,
                IsHitTestVisible = false, ShowInTaskbar = false,
                Content = new Viewbox { Child = canvas, Stretch = Stretch.Fill }
            };
            excluded = Buddy.Prepare(surface);
        }

        public void Clear()
        {
            surface.Hide();
            canvas.Children.Clear();
        }

        public void Draw(string shape, ArrayList bounds, ArrayList geometry)
        {
            if (shape == "clear") { Clear(); return; }
            if (!excluded) throw new InvalidOperationException("Windows 无法从截图中排除标记层。");
            var b = bounds.Cast<object>().Select(Convert.ToDouble).ToArray();
            var g = geometry.Cast<object>().Select(Convert.ToDouble).ToArray();
            if (!Visible)
            {
                canvas.Width = b[2];
                canvas.Height = b[3];
                surface.Show();
                Buddy.Place(surface, b);
            }
            Geometry path;
            var origin = new Point(g[0], g[1]);
            switch (shape)
            {
                case "circle": path = new EllipseGeometry(origin, g[2], g[3]); break;
                case "highlight": path = new RectangleGeometry(new Rect(origin, new Size(g[2], g[3])), 8, 8); break;
                case "arrow":
                    var tip = new Point(g[2], g[3]);
                    var delta = origin - tip;
                    if (delta.Length == 0) return;
                    delta *= Math.Min(.4, 22 / delta.Length);
                    var wing = new Vector(-delta.Y, delta.X) * .55;
                    path = new GeometryGroup { Children = {
                        new LineGeometry(origin, tip),
                        new LineGeometry(tip, tip + delta + wing),
                        new LineGeometry(tip, tip + delta - wing)
                    }};
                    break;
                default: throw new ArgumentException("Unknown drawing");
            }
            canvas.Children.Add(new Path {
                Data = path, Stroke = new SolidColorBrush(Color.FromRgb(255, 98, 51)), StrokeThickness = 5,
                StrokeStartLineCap = PenLineCap.Round, StrokeEndLineCap = PenLineCap.Round,
                Fill = shape == "highlight" ? new SolidColorBrush(Color.FromArgb(48, 255, 175, 55)) : null
            });
        }
    }
}
