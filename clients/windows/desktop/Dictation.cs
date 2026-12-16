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
                speech.SetInputToDefaultAudioDevice();
                return speech;
            }
            catch { speech.Dispose(); throw; }
        }

        public async Task Listen(Action<string> append, Action<string> done)
        {
            if (Active) return;
            starting = true;
            try
            {
                var source = await Task.Run(() => Open());
                if (!starting) { source.Dispose(); return; }
                engine = source;
                source.SpeechRecognized += (s, e) => dispatcher.BeginInvoke(new Action(() => {
                    if (source == engine) append(e.Result.Text);
                }));
                source.RecognizeCompleted += (s, e) => dispatcher.BeginInvoke(new Action(() => {
                    if (source != engine) return;
                    Dispose();
                    done(e.Error == null ? "听写结束，请核对文字" : e.Error.Message);
                }));
                source.RecognizeAsync(RecognizeMode.Multiple);
                limit.Start();
            }
            catch (Exception e) { Dispose(); done(e.Message); }
            finally { starting = false; }
        }

        public void Stop()
        {
            limit.Stop();
            if (engine != null) engine.RecognizeAsyncStop();
        }

        public void Dispose()
        {
            starting = false;
            limit.Stop();
            var old = engine;
            engine = null;
            if (old != null) old.Dispose();
        }
    }
}
