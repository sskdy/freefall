using System;
using System.Linq;
using System.Speech.Recognition;
using System.Windows.Threading;
using System.Threading.Tasks;

namespace Freefall
{
    // Local dictation only. Recognition never submits a task.
    sealed class Dictation : IDisposable
    {
        SpeechRecognitionEngine engine;
        readonly DispatcherTimer limit = new DispatcherTimer { Interval = TimeSpan.FromSeconds(45) };
        readonly Dispatcher dispatcher = Dispatcher.CurrentDispatcher;
        bool starting;
        int generation;
        bool stopping, released;
        public event Action<int> Level;
        public bool Active { get { return starting || engine != null; } }

        public Dictation()
        {
            limit.Tick += delegate { Stop(); };
        }

        static SpeechRecognitionEngine Open()
        {
            var installed = SpeechRecognitionEngine.InstalledRecognizers();
            var info = installed.FirstOrDefault(r => r.Culture.Equals(System.Globalization.CultureInfo.CurrentUICulture))
                ?? installed.FirstOrDefault();
            if (info == null) throw new InvalidOperationException("请在 Windows 中安装语音识别语言包。");
            var speech = new SpeechRecognitionEngine(info);
            try
            {
                speech.LoadGrammar(new DictationGrammar());
                return speech;
            }
            catch { speech.Dispose(); throw; }
        }

        public async Task Listen(Action<string> append, Action<string, bool> done, Func<bool> stillHeld)
        {
            if (Active) return;
            int ticket = ++generation;
            starting = true;
            try
            {
                var source = await Task.Run(() => Open());
                if (ticket != generation) { source.Dispose(); return; }
                if (!stillHeld()) {
                    source.Dispose();
                    Dispose();
                    done("已松开快捷键，请按住说话", false);
                    return;
                }
                engine = source;
                source.SetInputToDefaultAudioDevice();
                source.AudioLevelUpdated += (s, e) => dispatcher.BeginInvoke(new Action(() => {
                    if (source == engine && Level != null) Level(e.AudioLevel);
                }));
                source.SpeechRecognized += (s, e) => dispatcher.BeginInvoke(new Action(() => {
                    if (source == engine) append(e.Result.Text);
                }));
                source.RecognizeCompleted += (s, e) => dispatcher.BeginInvoke(new Action(() => {
                    if (source != engine) return;
                    bool submit = released && !e.Cancelled && e.Error == null;
                    Dispose();
                    done(e.Error == null ? "听写结束，请核对文字" : e.Error.Message, submit);
                }));
                source.RecognizeAsync(RecognizeMode.Multiple);
                limit.Start();
            }
            catch (Exception e) {
                if (ticket == generation) { Dispose(); done(e.Message, false); }
            }
            finally { if (ticket == generation) starting = false; }
        }

        public void Stop(bool keyReleased = false)
        {
            limit.Stop();
            if (engine != null && !stopping) {
                stopping = true;
                released = keyReleased;
                engine.RecognizeAsyncStop();
            }
        }

        public void Dispose()
        {
            ++generation;
            starting = stopping = released = false;
            limit.Stop();
            var old = engine;
            engine = null;
            if (old != null) old.Dispose();
        }
    }
}
