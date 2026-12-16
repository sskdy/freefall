using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Collections.Generic;

namespace Freefall
{
    // A process owns exactly one task. No socket, global service or secrets in argv.
    sealed class Worker : IDisposable
    {
        readonly Process child = new Process();
        readonly JavaScriptSerializer json = new JavaScriptSerializer();
        StreamWriter pipe;
        readonly System.Threading.SemaphoreSlim writing = new System.Threading.SemaphoreSlim(1);
        public bool Submitted { get; private set; }

        public enum Request { Session, Models, Windows }

        public Worker(Request request = Request.Session)
        {
            string root = Directory.GetParent(AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\')).FullName;
            string python = Path.Combine(root, @"brain\python\python.exe");
            if (!File.Exists(python))
                python = Path.Combine(root, @".venv\Scripts\python.exe");
            if (!File.Exists(python))
                throw new FileNotFoundException("找不到 Freefall 的 Python 环境，请先按 Windows 说明构建。");
            string option = request == Request.Models ? " --models" : request == Request.Windows ? " --windows" : "";
            if (request != Request.Windows) option = " --project-env" + option;
            child.StartInfo = new ProcessStartInfo(python, "-I -B -X utf8 -m freefall.desktop" + option) {
                UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = root,
                RedirectStandardInput = true, RedirectStandardOutput = true,
                StandardOutputEncoding = Encoding.UTF8, RedirectStandardError = true
            };
            child.ErrorDataReceived += delegate { }; // diagnostics never become control events
            child.Start();
            child.BeginErrorReadLine();
            pipe = new StreamWriter(child.StandardInput.BaseStream, new UTF8Encoding(false)) { AutoFlush = true };
        }

        public async Task Submit(object data)
        {
            // A long request can exceed the pipe buffer while Python starts.
            string line = json.Serialize(data);
            await Task.Run(() => pipe.WriteLine(line));
            Submitted = true;
        }

        public async void Send(object data)
        {
            try { await Reply(data); }
            catch (IOException) { }
            catch (ObjectDisposedException) { }
        }

        public async Task Reply(object data)
        {
            await writing.WaitAsync();
            try { await pipe.WriteLineAsync(json.Serialize(data)); }
            finally { writing.Release(); }
        }

        public async Task<int> Read(Action<Dictionary<string, object>> handle,
                                    Func<Dictionary<string, object>, Task> automation = null)
        {
            string line;
            while ((line = await child.StandardOutput.ReadLineAsync()) != null) {
                var msg = json.Deserialize<Dictionary<string, object>>(line);
                if (automation != null && (string)msg["type"] == "uia") await automation(msg);
                else handle(msg);
            }
            await Task.Run(() => child.WaitForExit());
            return child.ExitCode;
        }

        public void Dispose()
        {
            // EOF requests cooperative cancellation, including release of held keys.
            try { if (pipe != null) pipe.Close(); }
            catch (IOException) { }
            child.Dispose();
        }
    }
}
