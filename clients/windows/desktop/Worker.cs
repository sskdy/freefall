using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Collections.Generic;

namespace Freefall
{
    // A private host handles serial requests. Helpers keep their one-shot protocol.
    sealed class Worker : IDisposable
    {
        readonly Process child = new Process();
        readonly JavaScriptSerializer json = new JavaScriptSerializer();
        StreamWriter pipe;
        readonly System.Threading.SemaphoreSlim writing = new System.Threading.SemaphoreSlim(1);
        public bool Submitted { get; private set; }

        readonly bool host;
        int sequence;
        public int Sequence { get { return sequence; } }
        bool disposed;
        public bool Reusable { get { return !disposed && host && !Submitted && !child.HasExited; } }
        public enum Request { Session, Models, Windows, Host }

        internal static ProcessStartInfo Python(string arguments)
        {
            string root = Directory.GetParent(AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\')).FullName;
            string python = Path.Combine(root, @"brain\python\python.exe");
            if (!File.Exists(python))
                python = Path.Combine(root, @".venv\Scripts\python.exe");
            if (!File.Exists(python))
                throw new FileNotFoundException("找不到 Freefall 的 Python 环境，请先按 Windows 说明构建。");
            return new ProcessStartInfo(python, "-I -B -X utf8 -m " + arguments) {
                UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = root,
                RedirectStandardInput = true, RedirectStandardOutput = true,
                StandardOutputEncoding = Encoding.UTF8, RedirectStandardError = true
            };
        }

        public Worker(Request request = Request.Session)
        {
            string option = request == Request.Models ? " --models" : request == Request.Windows ? " --windows" : "";
            host = request == Request.Host;
            if (host) option = " --serve";
            if (request != Request.Windows) option = " --project-env" + option;
            child.StartInfo = Python("freefall.desktop" + option);
            child.ErrorDataReceived += delegate { }; // diagnostics never become control events
            child.Start();
            child.BeginErrorReadLine();
            pipe = new StreamWriter(child.StandardInput.BaseStream, new UTF8Encoding(false)) { AutoFlush = true };
        }

        public async Task Submit(object data)
        {
            // A long request can exceed the pipe buffer while Python starts.
            if (Submitted) throw new InvalidOperationException("已有任务在执行");
            if (host) data = new { request = data, seq = ++sequence };
            await Write(data);
            Submitted = true;
        }

        public async void Send(object data)
        {
            try { await Reply(data); }
            catch (IOException) { }
            catch (ObjectDisposedException) { }
        }

        public Task Reply(object data)
        {
            if (host) data = new { control = data, seq = sequence };
            return Write(data);
        }

        async Task Write(object data)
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
                if (host && (string)msg["type"] == "end") {
                    if ((int)msg["seq"] != sequence) throw new InvalidDataException("会话序号不一致");
                    Submitted = false;
                    return (int)msg["code"];
                }
                if (automation != null && (string)msg["type"] == "uia") await automation(msg);
                else handle(msg);
            }
            await Task.Run(() => child.WaitForExit());
            return child.ExitCode;
        }

        // Only used for a one-shot diagnostic worker that owns no input.
        public void AbortProbe()
        {
            if (host) throw new InvalidOperationException();
            try { if (!child.HasExited) child.Kill(); } catch (InvalidOperationException) { }
        }

        public void Dispose()
        {
            if (disposed) return;
            disposed = true;
            // EOF requests cooperative cancellation, including release of held keys.
            try { if (pipe != null) pipe.Close(); }
            catch (IOException) { }
            child.Dispose();
        }
    }
}
