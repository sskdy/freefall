using System;
using System.Collections;
using System.Collections.Generic;
using System.Linq;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Runtime.InteropServices;
using Map = System.Collections.Generic.Dictionary<string, object>;

namespace Freefall
{
    sealed class LibraryView
    {
        readonly Window dialog = App.Load("Library.xaml");
        readonly string provider, endpoint;
        readonly object target;
        readonly List<Map> runs = new List<Map>();
        readonly ListBox entries, notes;
        public string Replay;
        public Map Settings;

        [DllImport("user32.dll")] static extern bool SetWindowDisplayAffinity(IntPtr hwnd, uint affinity);
        T Get<T>(string name) where T : class { return (T)dialog.FindName(name); }
        Button Button(string name) { return Get<Button>(name); }
        void Notice(string text) { Get<TextBlock>("Notice").Text = text; }
        static Map Row(ListBox box) { var item = box.SelectedItem as ListBoxItem; return item == null ? null : (Map)item.Tag; }
        static ListBoxItem Item(Map row, string label)
        {
            return new ListBoxItem { Tag = row, Content = new TextBlock { Text = label, TextWrapping = TextWrapping.Wrap } };
        }

        public LibraryView(Window owner, string model, ComboBoxItem window, string address = "")
        {
            dialog.Owner = owner;
            dialog.Closing += (sender, e) => { if (!dialog.IsEnabled) e.Cancel = true; };
            endpoint = address;
            provider = model;
            target = window == null ? null : window.Tag;
            entries = Get<ListBox>("Runs");
            notes = Get<ListBox>("Notes");
            Get<TextBlock>("Policy").Text = "仅保存在本机，用当前 Windows 帐户加密。启用记忆会把偏好、应用备注和近期任务发给相应规划模型。历史独立保存，最多 100 条。请勿输入密码等敏感信息。";
            Get<TextBlock>("Scope").Text = "新偏好适用于 " + model + " 和当前服务地址。应用备注只在共享对应应用时使用。\n" +
                (target == null ? "如需添加应用备注，请先在主面板选择窗口。" : "所选窗口 · " + window.Content);
            Button("AppNote").IsEnabled = target != null;
            Get<TextBox>("Search").TextChanged += delegate { Filter(); };
            entries.SelectionChanged += delegate { Detail(); };
            Button("Replay").Click += delegate {
                var row = Row(entries);
                if (row == null || !(bool)row["replayable"]) return;
                Replay = (string)row["title"];
                dialog.Close();
            };
            Button("Copy").Click += delegate {
                try { Clipboard.SetText(Get<TextBox>("Detail").Text); Notice("已复制到剪贴板"); }
                catch (ExternalException) { Notice("剪贴板暂不可用"); }
            };
            Button("SaveSettings").Click += async delegate { await Update("settings"); };
            Button("Preference").Click += async delegate { await Update("save", "preference"); };
            Button("AppNote").Click += async delegate { await Update("save", "note"); };
            Button("Pin").Click += async delegate {
                var row = Row(notes);
                if (row == null || (string)row["kind"] != "recent" || !(bool)row["current"]) {
                    Notice("请选择当前模型的一条近期任务");
                    return;
                }
                Get<TextBox>("Note").Text = (string)row["title"];
                await Update("save", "preference");
            };
            Button("Delete").Click += async delegate { await Remove(entries); };
            Button("Forget").Click += async delegate { await Remove(notes); };
            Button("ClearHistory").Click += async delegate { await Remove(null, "history"); };
            Button("ClearMemory").Click += async delegate { await Remove(null, "memory"); };
            dialog.Loaded += async delegate {
                SetWindowDisplayAffinity(new WindowInteropHelper(dialog).Handle, Buddy.ExcludeFromCapture);
                await Update("list");
            };
        }

        public void Show() { dialog.ShowDialog(); }

        async Task Remove(ListBox list, string kind = null)
        {
            var row = list == null ? null : Row(list);
            if (list != null && row == null) return;
            var prompt = row != null ? "永久删除所选记录？" :
                kind == "history" ? "永久删除全部任务历史？已保存的记忆将保留。" : "永久删除所有模型的偏好、应用备注和近期任务？任务历史将保留。";
            if (MessageBox.Show(dialog, prompt, "Freefall", MessageBoxButton.YesNo, MessageBoxImage.Warning,
                MessageBoxResult.No) == MessageBoxResult.Yes)
                await Update(row == null ? "clear" : "delete", row == null ? kind : (string)row["kind"], row == null ? null : row["id"]);
        }

        async Task Update(string op, string kind = null, object id = null)
        {
            if (!dialog.IsEnabled) return;
            dialog.IsEnabled = false;
            Notice("正在读取本地记录…");
            try {
                using (var client = new Worker()) {
                    var values = new { long_memory = Get<CheckBox>("Remember").IsChecked == true,
                                       archive = Get<CheckBox>("Archive").IsChecked == true };
                    await client.Submit(new { library = op, kind, id, provider, endpoint, window = target, values,
                                              text = Get<TextBox>("Note").Text });
                    var history = new List<Map>();
                    var memory = new List<Map>();
                    int code = await client.Read(msg => {
                        if ((string)msg["type"] == "library_rows") {
                            var rows = (string)msg["kind"] == "history" ? history : memory;
                            rows.AddRange(((IEnumerable)msg["rows"]).Cast<Map>());
                            return;
                        }
                        if ((string)msg["type"] != "library") throw new InvalidOperationException((string)msg["text"]);
                        Settings = (Map)msg["settings"];
                        if (op == "list" || op == "settings") {
                            Get<CheckBox>("Remember").IsChecked = (bool)Settings["long_memory"];
                            Get<CheckBox>("Archive").IsChecked = (bool)Settings["archive"];
                        }
                        SetHistory(history);
                        notes.Items.Clear();
                        foreach (Map row in memory) {
                            string type = (string)row["kind"];
                            string label = type == "note" ? "应用备注" : type == "recent" ? "近期任务" : "偏好";
                            string modelScope = (bool)row["current"] ? "当前模型" : "其他模型或服务";
                            notes.Items.Add(Item(row, label + " · " + modelScope + "  " + row["app"] + "  " + row["title"]));
                        }
                        if (op == "save") Get<TextBox>("Note").Clear();
                        Notice(op == "list" ? "历史回放会载入原指令。请核对共享范围后手动开始预演。" : "本地记录已更新");
                    });
                    if (code != 0) Notice("无法访问记录");
                }
            } catch (Exception e) { Notice(e.Message); }
            finally { dialog.IsEnabled = true; }
        }

        internal void SetHistory(IEnumerable<Map> history)
        {
            runs.Clear();
            runs.AddRange(history);
            Filter();
        }

        internal string Search(string term)
        {
            Get<TextBox>("Search").Text = term;
            return Get<TextBox>("Detail").Text;
        }

        static string Metadata(Map row)
        {
            var at = DateTimeOffset.FromUnixTimeSeconds(Convert.ToInt64(row["at"])).LocalDateTime;
            return String.Format("{0:yyyy-MM-dd HH:mm}   {1} · {2} · {3:0.0}s", at, row["mode"], row["status"], row["seconds"]);
        }

        void Filter()
        {
            entries.Items.Clear();
            var term = Get<TextBox>("Search").Text.Trim();
            string lastGroup = null;
            ListBoxItem first = null;
            foreach (var row in runs) {
                string title = (string)row["title"];
                if ((title + " " + Metadata(row)).IndexOf(term, StringComparison.CurrentCultureIgnoreCase) < 0) continue;
                var date = DateTimeOffset.FromUnixTimeSeconds(Convert.ToInt64(row["at"])).LocalDateTime.Date;
                string group = date == DateTime.Today ? "今天" : date == DateTime.Today.AddDays(-1) ? "昨天" : "更早";
                if (group != lastGroup) {
                    entries.Items.Add(new ListBoxItem { Content = group, IsEnabled = false, FontWeight = FontWeights.SemiBold });
                    lastGroup = group;
                }
                var item = Item(row, title + "\n" + Metadata(row));
                entries.Items.Add(item);
                if (first == null) first = item;
            }
            entries.SelectedItem = first;
            Detail();
        }

        void Detail()
        {
            var row = Row(entries);
            Button("Replay").IsEnabled = row != null && (bool)row["replayable"];
            Button("Delete").IsEnabled = Button("Copy").IsEnabled = row != null;
            var detail = Get<TextBox>("Detail");
            if (row == null) { detail.Text = "暂无匹配的任务"; return; }
            var lines = ((IEnumerable)row["steps"]).Cast<ArrayList>()
                .Select(step => {
                    var line = String.Format("+{0:0.00}s   {1}   {2}", step[2], step[0], step[1]);
                    if (step.Count < 4) return line;
                    var clocks = ((ArrayList)step[3]).Cast<object>().ToArray();
                    if (clocks.All(value => value == null)) return line;
                    var phases = new[] { "观察", "传输", "推理", "执行", "响应", "检查" };
                    return line + "\n" + String.Join("  ", phases.Zip(clocks, (phase, value) =>
                        phase + (value == null ? " —" : String.Format(" {0:0}ms", value)))) + "\n";
                });
            detail.Text = row["title"] + "\n" + Metadata(row) + "\n\n" + String.Join("\n", lines);
        }
    }
}
