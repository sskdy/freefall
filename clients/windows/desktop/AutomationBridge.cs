using System;
using System.Collections;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Threading;
using Map = System.Collections.Generic.Dictionary<string, object>;

namespace Freefall
{
    sealed class AutomationBridge : IDisposable
    {
        readonly Process child = new Process();
        readonly JavaScriptSerializer json = new JavaScriptSerializer();
        readonly SemaphoreSlim serial = new SemaphoreSlim(1);
        readonly DispatcherTimer tick = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(250) };
        readonly Ink ink;
        readonly object window;
        readonly bool background;
        readonly StreamWriter pipe;
        bool disposed, finished, polling;

        public AutomationBridge(Ink ink, object window, bool background)
        {
            this.ink = ink;
            this.window = window;
            this.background = background;
            child.StartInfo = new ProcessStartInfo(typeof(App).Assembly.Location, "--uia") {
                UseShellExecute = false, CreateNoWindow = true, RedirectStandardInput = true,
                RedirectStandardOutput = true, StandardOutputEncoding = Encoding.UTF8
            };
            child.Start();
            pipe = new StreamWriter(child.StandardInput.BaseStream, new UTF8Encoding(false)) { AutoFlush = true };
            tick.Tick += Poll;
            if (ink != null) tick.Start();
        }

        async Task<Map> Exchange(Map msg)
        {
            msg["window"] = window;
            msg["background"] = background;
            msg["keep"] = ink == null ? new string[0] : ink.Anchors;
            await pipe.WriteLineAsync(json.Serialize(msg));
            var response = json.Deserialize<Map>(await child.StandardOutput.ReadLineAsync());
            if (response == null || response.ContainsKey("failed")) throw new IOException();
            return response;
        }

        public async Task<Map> Request(Map msg)
        {
            await serial.WaitAsync();
            try {
                if (disposed) throw new ObjectDisposedException("UIA");
                var reply = Exchange(msg);
                if (await Task.WhenAny(reply, Task.Delay(TimeSpan.FromSeconds(2))) != reply) {
                    if (!disposed && ink != null) ink.Clear();
                    Dispose();
                    try { await reply; } catch (Exception) { }
                    throw new TimeoutException();
                }
                return await reply;
            } finally { serial.Release(); }
        }

        async void Poll(object sender, EventArgs args)
        {
            if (disposed || polling || serial.CurrentCount == 0) return;
            if (ink.Anchors.Length == 0) {
                if (finished) Dispose();
                return;
            }
            polling = true;
            try {
                var queried = ink.Anchors;
                var reply = await Request(new Map { { "op", "track" } });
                if (!disposed && queried.SequenceEqual(ink.Anchors))
                    ink.Follow((Map)reply["offsets"], (ArrayList)reply["bounds"]);
            } catch (Exception) {
                if (!disposed) { ink.Clear(); Dispose(); }
            } finally { polling = false; }
        }

        public void Finish()
        {
            finished = true;
            if (ink.Anchors.Length == 0) Dispose();
        }

        public void Dispose()
        {
            if (disposed) return;
            disposed = true;
            tick.Stop();
            // An idle helper may hold Office COM proxies. EOF lets the CLR
            // release them normally. Abort a pending action immediately.
            if (serial.CurrentCount == 0) { Terminate(); return; }
            try { pipe.Close(); }
            catch (IOException) { Terminate(); return; }
            Task.Run(() => {
                try { child.WaitForExit(1500); }
                finally { Terminate(); }
            });
        }

        void Terminate()
        {
            try { if (!child.HasExited) child.Kill(); }
            catch (InvalidOperationException) { }
            finally { child.Dispose(); }
        }
    }
}
