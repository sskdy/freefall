using System;
using System.Linq;
using System.Speech.Recognition;
using System.Speech.AudioFormat;
using System.Windows.Threading;
using System.Threading.Tasks;

namespace Freefall
{
    // The selected recognizer supplies text. Submission stays with the panel.
    sealed class Dictation : IDisposable
    {
        SpeechRecognitionEngine engine;
        public string Recognizer;
        public object Microphone;
        public bool DeviceLost;
        public string InputEngine;
        public string Model, Url, Language;
        Worker capture;
        AudioPipe audio;
        readonly DispatcherTimer limit = new DispatcherTimer { Interval = TimeSpan.FromSeconds(45) };
        readonly Dispatcher dispatcher = Dispatcher.CurrentDispatcher;
        bool starting;
        int generation;
        bool stopping, released;
        public event Action<int> Level;
        public event Action<string> Preview;
        public bool Active { get { return starting || engine != null || capture != null; } }

        public Dictation()
        {
            limit.Tick += delegate { Stop(); };
        }

        static SpeechRecognitionEngine Open(string id)
        {
            var installed = SpeechRecognitionEngine.InstalledRecognizers();
            var info = !String.IsNullOrEmpty(id) ? installed.FirstOrDefault(r => r.Id == id) :
                installed.FirstOrDefault(r => r.Culture.Equals(System.Globalization.CultureInfo.CurrentUICulture))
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

        async Task Capture(int ticket, VoiceRequest request, Action<string> append, Action<string, bool> done,
                           bool continuous)
        {
            try {
                var child = capture = new Worker();
                await child.Submit(new { voice = "listen", microphone = Microphone, engine = InputEngine,
                                         model = Model, url = Url, language = Language });
                if (ticket != generation) return;
                if (stopping) child.Send(new { finish = true });
                bool finished = false;
                int code = await child.Read(msg => {
                    if (ticket != generation) return;
                    switch ((string)msg["type"]) {
                        case "error":
                            DeviceLost = msg.ContainsKey("recover") && (string)msg["recover"] == "microphone";
                            throw new InvalidOperationException((string)msg["text"]);
                        case "pcm": audio.Feed(Convert.FromBase64String((string)msg["pcm"])); break;
                        case "level": if (Level != null) Level((int)msg["value"]); break;
                        case "words":
                            string words = (string)msg["text"];
                            if (String.IsNullOrWhiteSpace(words)) request.Reject();
                            else {
                                if (!continuous) request.Append(words);
                                append(words);
                            }
                            break;
                        case "finished": finished = true; break;
                    }
                });
                if (ticket != generation) return;
                if (code != 0 || !finished) throw new InvalidOperationException("录音中断，请检查输入设备");
                if (audio != null) { audio.Finish(); return; }
                bool submit = released && !request.Incomplete;
                Dispose();
                done("听写结束，请核对文字", submit);
            }
            catch (Exception e) {
                if (ticket == generation) { Dispose(); done(e.Message, false); }
            }
        }

        public async Task Listen(VoiceRequest request, Action<string> append, Action<string, bool> done,
                                 Func<bool> stillHeld, bool continuous = false)
        {
            if (Active) return;
            DeviceLost = false;
            int ticket = ++generation;
            starting = true;
            try
            {
                if (InputEngine != "windows") {
                    if (!stillHeld()) { Dispose(); done("已松开快捷键，请按住说话", false); return; }
                    if (!continuous) limit.Start();
                    await Capture(ticket, request, append, done, continuous);
                    return;
                }
                var source = await Task.Run(() => Open(Recognizer));
                if (ticket != generation) { source.Dispose(); return; }
                if (!stillHeld() || stopping) {
                    source.Dispose();
                    Dispose();
                    done("已松开快捷键，请按住说话", false);
                    return;
                }
                engine = source;
                if (Microphone == null) {
                    try { source.SetInputToDefaultAudioDevice(); }
                    catch (InvalidOperationException) { DeviceLost = continuous; throw; }
                }
                else {
                    audio = new AudioPipe();
                    source.SetInputToAudioStream(audio, new SpeechAudioFormatInfo(24000,
                        AudioBitsPerSample.Sixteen, AudioChannel.Mono));
                }
                source.AudioLevelUpdated += (s, e) => dispatcher.BeginInvoke(new Action(() => {
                    if (source == engine && Level != null) Level(e.AudioLevel);
                }));
                source.SpeechHypothesized += (s, e) => dispatcher.BeginInvoke(new Action(() => {
                    if (source != engine) return;
                    request.Preview = e.Result.Text;
                    if (Preview != null) Preview(request.Preview);
                }));
                source.SpeechRecognitionRejected += (s, e) => dispatcher.BeginInvoke(new Action(() => {
                    if (source != engine) return;
                    request.Reject();
                    if (Preview != null) Preview("有一段没听清，请在结束后核对");
                }));
                source.SpeechRecognized += (s, e) => dispatcher.BeginInvoke(new Action(() => {
                    if (source != engine) return;
                    if (!continuous) request.Append(e.Result.Text);
                    if (Preview != null) Preview(null);
                    append(e.Result.Text);
                }));
                source.RecognizeCompleted += (s, e) => dispatcher.BeginInvoke(new Action(() => {
                    if (source != engine) return;
                    DeviceLost = continuous && !stopping && (e.Error != null || e.InputStreamEnded);
                    bool submit = released && !e.Cancelled && e.Error == null;
                    Dispose();
                    done(e.Error != null ? e.Error.Message : request.Incomplete ?
                        "部分语音未识别，请核对后手动发送" : "听写结束，请核对文字", submit);
                }));
                source.RecognizeAsync(RecognizeMode.Multiple);
                if (!continuous) limit.Start();
                if (audio != null) await Capture(ticket, request, append, done, continuous);
            }
            catch (Exception e) {
                if (ticket == generation) { Dispose(); done(e.Message, false); }
            }
            finally { if (ticket == generation) starting = false; }
        }

        public void Stop(bool keyReleased = false)
        {
            limit.Stop();
            if (Active && !stopping) {
                stopping = true;
                released = keyReleased;
                if (capture != null) {
                    if (capture.Submitted) capture.Send(new { finish = true });
                } else if (engine != null) engine.RecognizeAsyncStop();
            }
        }

        public void Dispose()
        {
            ++generation;
            starting = stopping = released = false;
            limit.Stop();
            if (Preview != null) Preview(null);
            if (capture != null) { capture.Dispose(); capture = null; }
            if (audio != null) { audio.Finish(); audio = null; }
            var old = engine;
            engine = null;
            if (old != null) old.Dispose();
        }
    }
}
