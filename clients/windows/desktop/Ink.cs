using System;
using System.Collections;
using System.Collections.Generic;
using System.Linq;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Shapes;

namespace Freefall
{
    // One click-through surface, in the physical coordinates of the captured region.
    sealed class Ink
    {
        // Match FreefallCore.DrawLimits. Only live visuals have an animation clock.
        const int MaxVisible = 24, MaxKept = 8;
        const double Lifetime = 6;
        readonly Canvas canvas = new Canvas { ClipToBounds = true };
        readonly Window surface;
        bool excluded;
        bool enabled = true;
        public void Configure(DesktopOptions prefs)
        {
            Clear();
            enabled = prefs.Draw;
            excluded = CaptureProtection.Apply(surface, prefs.HideInkFromCapture());
        }
        readonly List<Mark> marks = new List<Mark>();
        bool paused;
        public bool Visible { get { return surface.IsVisible && !paused; } }

        public void Pause(bool value)
        {
            if (paused == value) return;
            paused = value;
            // Keep tracking anchors while transparent. A hidden control can
            // still invalidate its mark, but time away doesn't consume its life.
            surface.Opacity = paused ? 0 : 1;
            foreach (var mark in marks) mark.Pause(paused);
            if (VisibilityChanged != null) VisibilityChanged(Visible);
        }
        public event Action<bool> VisibilityChanged;
        public bool Kept { get { return marks.Any(m => m.Keep); } }
        public int Count { get { return marks.Count; } }
        double[] region;
        public string[] Anchors { get { return marks.Select(m => m.Anchor).Where(a => a != null).Distinct().ToArray(); } }

        sealed class Mark
        {
            public string Id, Anchor;
            public Vector Shift;
            public bool Keep;
            public AnimationClock Fade;
            public void Pause(bool value)
            {
                if (Fade == null) return;
                if (value) Fade.Controller.Pause();
                else Fade.Controller.Resume();
            }
            public Rect Bounds = Rect.Empty;
            public readonly Canvas Layer = new Canvas { IsHitTestVisible = false };

            public void Add(FrameworkElement item, Rect area)
            {
                Bounds.Union(area);
                Layer.Children.Add(item);
            }
        }

        public Ink()
        {
            surface = new Window {
                WindowStyle = WindowStyle.None, AllowsTransparency = true, Background = Brushes.Transparent,
                ResizeMode = ResizeMode.NoResize, Topmost = true, Focusable = false, ShowActivated = false,
                IsHitTestVisible = false, ShowInTaskbar = false,
                Content = new Viewbox { Child = canvas, Stretch = Stretch.Fill }
            };
            excluded = Buddy.Prepare(surface);
            surface.IsVisibleChanged += delegate { if (VisibilityChanged != null) VisibilityChanged(Visible); };
        }

        void Remove(Mark mark)
        {
            if (!marks.Remove(mark)) return;
            mark.Layer.BeginAnimation(UIElement.OpacityProperty, null);
            canvas.Children.Remove(mark.Layer);
        }

        public void Clear()
        {
            foreach (var mark in marks.ToArray()) Remove(mark);
            surface.Hide();
        }

        static Brush Paint(string value)
        {
            if (value == null) return (Brush)Application.Current.FindResource("Accent");
            // The wire format is RGBA, WPF takes ARGB. Mint has no WPF named colour.
            if (value == "mint") value = "#00bfa5";
            if (value.StartsWith("#") && value.Length == 9) value = "#" + value.Substring(7) + value.Substring(1, 6);
            return new SolidColorBrush((Color)ColorConverter.ConvertFromString(value));
        }

        static Geometry Outline(string shape, double[] p, bool straight)
        {
            Point start = new Point(p[0], p[1]);
            switch (shape)
            {
                case "circle": return new EllipseGeometry(start, p[2], p[3]);
                case "ellipse": return new EllipseGeometry(new Rect(start, new Size(p[2], p[3])));
                case "box":
                case "highlight": return new RectangleGeometry(new Rect(start, new Size(p[2], p[3])), 8, 8);
                case "line": return new LineGeometry(start, new Point(p[2], p[3]));
                case "arrow":
                    var tip = new Point(p[2], p[3]);
                    var delta = start - tip;
                    if (delta.Length == 0) return Geometry.Empty;
                    var normal = new Vector(-delta.Y, delta.X);
                    var middle = tip + delta * .5 + normal * (straight ? 0 : .12);
                    var shaft = new PathFigure { StartPoint = start, IsFilled = false };
                    shaft.Segments.Add(new QuadraticBezierSegment(middle, tip, true));
                    var back = middle - tip;
                    back *= Math.Min(.8, 22 / back.Length);
                    var wing = new Vector(-back.Y, back.X) * .55;
                    return new GeometryGroup { Children = {
                        new PathGeometry(new[] { shaft }),
                        new LineGeometry(tip, tip + back + wing),
                        new LineGeometry(tip, tip + back - wing)
                    }};
                case "stroke":
                case "pen":
                case "marker":
                    var figure = new PathFigure { StartPoint = start, IsFilled = false };
                    for (int i = 2; i < p.Length; i += 2) {
                        var next = new Point(p[i], p[i + 1]);
                        if (shape == "stroke" && i + 2 < p.Length) {
                            var end = new Point((p[i] + p[i+2]) / 2, (p[i+1] + p[i+3]) / 2);
                            figure.Segments.Add(new QuadraticBezierSegment(next, end, true));
                        } else figure.Segments.Add(new LineSegment(next, true));
                    }
                    return new PathGeometry(new[] { figure });
                default: return null;
            }
        }

        // Render only text and formatting. No executable markup or clickable links.
        static TextBlock Caption(string text, bool answer)
        {
            var block = new TextBlock { Foreground = Brushes.White, FontSize = answer ? 16 : 14,
                TextWrapping = TextWrapping.Wrap, TextTrimming = TextTrimming.CharacterEllipsis };
            if (!answer) { block.Text = text; return block; }
            bool code = false, first = true;
            foreach (string line in text.Split('\n')) {
                if (line.StartsWith("~~~") || line.StartsWith("```")) { code = !code; continue; }
                if (!first) block.Inlines.Add(new System.Windows.Documents.LineBreak());
                first = false;
                string value = line;
                bool heading = !code && value.StartsWith("#");
                if (heading) value = value.TrimStart('#', ' ');
                if (!code && value.StartsWith("- ")) value = "•  " + value.Substring(2);
                var run = new System.Windows.Documents.Run(value);
                if (code) run.FontFamily = new FontFamily("Consolas");
                if (heading) { run.FontWeight = FontWeights.Bold; run.FontSize = 19; }
                block.Inlines.Add(run);
            }
            return block;
        }

        void Text(Mark mark, string shape, string text, Point anchor, Brush color)
        {
            bool answer = shape == "answer";
            bool card = shape == "card" || answer;
            var caption = Caption(text, answer);
            var box = new Border {
                Background = new SolidColorBrush(Color.FromArgb(241, 23, 26, 35)),
                Padding = card ? new Thickness(16, 12, 16, 12) : new Thickness(10, 5, 10, 5),
                CornerRadius = new CornerRadius(shape == "step" ? 18 : 9),
                BorderThickness = new Thickness(card ? 5 : 2, 2, 2, 2),
                BorderBrush = color, Child = caption,
                MaxWidth = Math.Min(card ? 480 : 280, canvas.Width),
                MaxHeight = canvas.Height * (card ? .55 : .25),
                ClipToBounds = true
            };
            box.Measure(new Size(canvas.Width, canvas.Height));
            var size = box.DesiredSize;
            double x = Math.Max(0, Math.Min(anchor.X, canvas.Width - size.Width));
            double y = Math.Max(0, Math.Min(anchor.Y, canvas.Height - size.Height));
            Canvas.SetLeft(box, x);
            Canvas.SetTop(box, y);
            mark.Add(box, new Rect(new Point(x, y), size));
        }

        static void Animate(Path path, double[] points, double speed)
        {
            if (!SystemParameters.ClientAreaAnimation) return;
            double length = 0;
            for (int i = 2; i < points.Length; i += 2)
                length += new Vector(points[i] - points[i-2], points[i+1] - points[i-1]).Length;
            if (length <= 0) return;
            double units = length / path.StrokeThickness;
            path.StrokeDashArray = new DoubleCollection { units, units };
            var duration = TimeSpan.FromSeconds(Math.Min(Lifetime / 2, length / speed));
            path.BeginAnimation(Shape.StrokeDashOffsetProperty, new DoubleAnimation(units, 0, duration));
        }

        void Render(Mark mark, string shape, double[] p, Dictionary<string, object> style)
        {
            var paint = Paint(style.ContainsKey("color") ? (string)style["color"] : null);
            var origin = p.Length == 0 ? new Point(16, 16) : new Point(p[0], p[1]);
            var outline = p.Length < 4 ? null : Outline(shape, p, style.ContainsKey("straight"));
            if (outline != null)
            {
                bool marker = shape == "marker";
                var path = new Path {
                    Data = outline, Stroke = paint, Opacity = marker ? .45 : 1,
                    StrokeThickness = style.ContainsKey("width") ? Convert.ToDouble(style["width"]) : marker ? 20 : 4,
                    StrokeStartLineCap = PenLineCap.Round, StrokeEndLineCap = PenLineCap.Round, StrokeLineJoin = PenLineJoin.Round
                };
                if (shape == "highlight") { path.Fill = paint.Clone(); path.Fill.Opacity = .18; }
                if (shape == "pen" || marker)
                    Animate(path, p, Convert.ToDouble(style["speed"]));
                mark.Add(path, outline.Bounds);
                origin = new Point(outline.Bounds.Left, outline.Bounds.Bottom + 5);
            }
            string text = style.ContainsKey("text") ? (string)style["text"] :
                          style.ContainsKey("label") ? (string)style["label"] : "";
            if (shape == "step") text = (style["n"] + "  " + text).Trim();
            if (text.Length > 0) Text(mark, shape, text, origin, paint);
        }

        public void Follow(Dictionary<string, object> offsets, ArrayList bounds)
        {
            if (!surface.IsVisible) return;
            var b = bounds.Cast<object>().Select(Convert.ToDouble).ToArray();
            if (b[2] != region[2] || b[3] != region[3]) { Clear(); return; }
            foreach (var mark in marks.Where(m => m.Anchor != null).ToArray()) {
                object raw;
                if (!offsets.TryGetValue(mark.Anchor, out raw)) { Remove(mark); continue; }
                var delta = (ArrayList)raw;
                var shift = new Vector(Convert.ToDouble(delta[0]) + region[0] - b[0],
                                       Convert.ToDouble(delta[1]) + region[1] - b[1]);
                if (shift == mark.Shift) continue;
                mark.Bounds.Offset(shift - mark.Shift);
                mark.Shift = shift;
                mark.Layer.RenderTransform = new TranslateTransform(shift.X, shift.Y);
            }
            if (marks.Count == 0) surface.Hide();
            else Buddy.Place(surface, b);
        }

        public void Draw(string shape, ArrayList bounds, ArrayList geometry, Dictionary<string, object> style = null,
                         string anchor = null)
        {
            if (shape == "clear") { Clear(); return; }
            if (!enabled) return;
            if (!excluded) throw new InvalidOperationException("Windows 无法从截图中排除标记层。");
            style = style ?? new Dictionary<string, object>();
            var p = geometry.Cast<object>().Select(Convert.ToDouble).ToArray();
            string id = style.ContainsKey("id") ? (string)style["id"] : null;
            if (id != null)
                foreach (var old in marks.Where(m => m.Id == id).ToArray()) Remove(old);
            if (shape == "erase") {
                if (p.Length == 4) {
                    var area = new Rect(p[0], p[1], p[2], p[3]);
                    foreach (var old in marks.Where(m => m.Bounds.IntersectsWith(area)).ToArray()) Remove(old);
                }
                if (marks.Count == 0) surface.Hide();
                return;
            }
            bool keep = style.ContainsKey("keep") && (bool)style["keep"];
            if (keep && marks.Count(m => m.Keep) >= MaxKept) return;
            if (marks.Count >= MaxVisible) Remove(marks.First(m => !m.Keep));
            if (!surface.IsVisible) {
                var b = bounds.Cast<object>().Select(Convert.ToDouble).ToArray();
                region = b;
                canvas.Width = b[2];
                canvas.Height = b[3];
                surface.Show();
                Buddy.Place(surface, b);
            }
            var mark = new Mark { Id = id, Keep = keep, Anchor = anchor };
            mark.Layer.Width = canvas.Width;
            mark.Layer.Height = canvas.Height;
            Render(mark, shape, p, style);
            marks.Add(mark);
            canvas.Children.Add(mark.Layer);
            if (!keep) {
                var fade = new DoubleAnimation(1, 0, TimeSpan.FromMilliseconds(300)) {
                    BeginTime = TimeSpan.FromSeconds(Lifetime)
                };
                fade.Completed += delegate {
                    Remove(mark);
                    if (marks.Count == 0) surface.Hide();
                };
                mark.Fade = fade.CreateClock();
                mark.Layer.ApplyAnimationClock(UIElement.OpacityProperty, mark.Fade);
                if (paused) mark.Pause(true);
            }
        }
    }
}
