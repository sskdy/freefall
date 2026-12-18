using System;
using System.Collections;
using System.IO;
using System.Linq;
using System.Media;
using System.Speech.Recognition;
using System.Speech.Synthesis;
using System.Threading.Tasks;
using System.Windows.Controls;
using Microsoft.Win32;
using Map = System.Collections.Generic.Dictionary<string, object>;

namespace Freefall
{
    sealed partial class App
    {
        const string VoicePath = @"Software\Freefall\Voice";
        Worker narrator;
        SoundPlayer player;
        int narration;
        bool loadedDevices;

        ComboBox Box(string name) { return Get<ComboBox>(name); }
        string Field(string name) { return Get<TextBox>(name).Text.Trim(); }
        object Choice(string name)
        {
            var item = Box(name).SelectedItem as ComboBoxItem;
            return item == null ? null : item.Tag;
        }
        int Speed { get { return (int)Get<Slider>("Rate").Value; } }
        bool CloudVoice { get { return Box("OutputEngine").SelectedIndex == 1; } }

        string localModel = "";
        void SetLocalModel(string name)
        {
            localModel = name;
            Get<TextBlock>("LocalStatus").Text = String.IsNullOrEmpty(name) ?
                "请在设置 → 本地模型中启用" : "已选择 " + name + " · CPU";
        }

        void ConfigureInput(bool localSession = false)
        {
            speech.Microphone = Choice("Microphone");
            speech.Recognizer = (string)Choice("Recognizer");
            bool bailian = (string)Choice("SpeechEngine") == "bailian";
            speech.InputEngine = options.LocalVoice || Box("SpeechEngine").SelectedIndex == 2 ? "local" :
                Box("SpeechEngine").SelectedIndex == 1 ? "whisper" :
                bailian && !localSession ? "bailian" : "windows";
            speech.Model = speech.InputEngine == "local" ? localModel : Field("WhisperModel");
            speech.Language = Field("WhisperLanguage");
            speech.Url = Field("WhisperUrl");
        }

        void InitVoice()
        {
            Box("Microphone").Items.Add(new ComboBoxItem { Content = "系统默认设备" });
            Box("Microphone").SelectedIndex = 0;
            Box("Recognizer").Items.Add(new ComboBoxItem { Content = "系统默认识别语言" });
            Box("Recognizer").SelectedIndex = 0;
            Box("SystemVoice").Items.Add(new ComboBoxItem { Content = "系统默认音色" });
            Box("SystemVoice").SelectedIndex = 0;
            // Same speech catalog as FreefallClient/Speech.swift.
            Box("CloudVoice").ItemsSource = new[] { "alloy", "ash", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer" };
            Box("CloudVoice").SelectedIndex = 0;
            Box("SpeechEngine").SelectionChanged += delegate {
                int index = Box("SpeechEngine").SelectedIndex;
                Visible("Recognizer", index == 0);
                Visible("LocalStatus", index == 2);
                Visible("WhisperOptions", index != 0);
                Get<TextBlock>("SpeechHelp").Text = (string)Choice("SpeechEngine") == "bailian" ?
                    "普通听写会将麦克风音频发送至阿里云百炼，按时长计费。语言可填 auto 或 zh。仅本地语音开启时使用离线模型。" :
                    index == 2 ? "语言代码（auto、zh、en 等）" :
                    "本机服务地址、模型和语言代码（auto、zh、en 等）";
                Visible("WhisperUrl", index == 1);
                Visible("WhisperModel", index == 1);
            };
            Box("OutputEngine").SelectionChanged += delegate {
                Silence();
                Visible("SystemVoice", !CloudVoice);
                Visible("CloudOptions", CloudVoice);
            };
            Btn("ReloadDevices").Click += async delegate { await LoadDevices(); };
            Get<Expander>("VoiceSettings").Expanded += async delegate {
                if (!loadedDevices) await LoadDevices();
            };
            Btn("Quiet").Click += delegate { Silence(); };
            Btn("ListenSample").Click += delegate {
                Silence();
                Narrate("你好，我是 Freefall。这是当前的朗读语速和音色。");
            };
            Btn("SaveVoice").Click += delegate {
                try {
                    using (var key = Registry.CurrentUser.CreateSubKey(VoicePath)) {
                        key.SetValue("Rate", Speed);
                        key.SetValue("LocalModel", localModel);
                        key.SetValue("SpeechEngine", Box("SpeechEngine").SelectedIndex);
                        key.SetValue("Recognizer", Choice("Recognizer") ?? "");
                        key.SetValue("SystemVoice", Choice("SystemVoice") ?? "");
                        key.SetValue("CloudVoice", Box("CloudVoice").SelectedItem);
                        var mic = Choice("Microphone") as Map;
                        key.SetValue("Device", mic == null ? -1 : mic["index"]);
                        key.SetValue("Name", mic == null ? "" : mic["name"]);
                        key.SetValue("WhisperModel", Field("WhisperModel"));
                        key.SetValue("WhisperLanguage", Field("WhisperLanguage"));
                    }
                    if (settings != null) Notice("已保存本机偏好。服务地址和云朗读仅本次有效。");
                    else Status("已保存本机偏好。服务地址和云朗读开关仅本次有效。");
                } catch (Exception e) { Status("保存语音偏好失败 · " + e.Message); }
            };
            if (smoke) return;
            try {
                using (var key = Registry.CurrentUser.OpenSubKey(VoicePath)) {
                    if (key == null) return;
                    Get<Slider>("Rate").Value = (int)key.GetValue("Rate", 0);
                    SetLocalModel((string)key.GetValue("LocalModel", ""));
                    int engine = (int)key.GetValue("SpeechEngine", 0);
                    Box("SpeechEngine").SelectedIndex = engine >= 0 && engine < Box("SpeechEngine").Items.Count ? engine : 0;
                    string voice = (string)key.GetValue("CloudVoice", "");
                    if (Box("CloudVoice").Items.Contains(voice)) Box("CloudVoice").SelectedItem = voice;
                    foreach (string field in new[] { "WhisperModel", "WhisperLanguage" })
                        Get<TextBox>(field).Text = (string)key.GetValue(field, Get<TextBox>(field).Text);
                    foreach (string name in new[] { "Recognizer", "SystemVoice" }) {
                        string value = (string)key.GetValue(name, "");
                        if (value != "") AddChoice(name, value, value, true);
                    }
                    int index = (int)key.GetValue("Device", -1);
                    string label = (string)key.GetValue("Name", "");
                    if (index >= 0) AddChoice("Microphone", label, new Map { {"index", index}, {"name", label} }, true);
                }
            } catch (Exception e) { Status("读取语音偏好失败 · " + e.Message); }
        }

        void AddChoice(string name, string label, object value, bool select)
        {
            var box = Box(name);
            var item = new ComboBoxItem { Content = label, Tag = value };
            box.Items.Add(item);
            if (select) box.SelectedItem = item;
        }

        void ResetChoices(string name)
        {
            var box = Box(name);
            while (box.Items.Count > 1) box.Items.RemoveAt(box.Items.Count - 1);
            box.SelectedIndex = 0;
        }

        async Task LoadDevices()
        {
            if (!Btn("ReloadDevices").IsEnabled) return;
            Btn("ReloadDevices").IsEnabled = false;
            try {
                using (var child = new Worker()) {
                    await child.Submit(new { voice = "devices" });
                    await child.Read(msg => {
                        if ((string)msg["type"] != "devices") throw new InvalidOperationException((string)msg["text"]);
                        var mic = Choice("Microphone") as Map;
                        ResetChoices("Microphone");
                        foreach (Map item in (IEnumerable)msg["options"])
                            AddChoice("Microphone", item["name"] + " · " + item["index"], item,
                                mic != null && Equals(item["index"], mic["index"]) && Equals(item["name"], mic["name"]));
                        if (mic != null && Choice("Microphone") == null)
                            AddChoice("Microphone", mic["name"] + " · 设备已变化，请重选", mic, true);
                    });
                }
                loadedDevices = true;
            } catch (Exception e) { Status("无法读取麦克风 · " + e.Message); }
            finally { Btn("ReloadDevices").IsEnabled = true; }
            try {
                var installed = SpeechRecognitionEngine.InstalledRecognizers();
                string id = (string)Choice("Recognizer");
                ResetChoices("Recognizer");
                foreach (var info in installed)
                    AddChoice("Recognizer", info.Culture.DisplayName + " · " + info.Name, info.Id, info.Id == id);
                if (id != null && Choice("Recognizer") == null)
                    AddChoice("Recognizer", id + " · 语言不可用", id, true);
            } catch (Exception e) { Status("无法读取语言包 · " + e.Message); }
            try {
                using (var synth = new SpeechSynthesizer()) {
                    string id = (string)Choice("SystemVoice");
                    ResetChoices("SystemVoice");
                    foreach (var v in synth.GetInstalledVoices().Where(x => x.Enabled).Select(x => x.VoiceInfo))
                        AddChoice("SystemVoice", v.Name + " · " + v.Culture.DisplayName, v.Name, v.Name == id);
                }
            } catch (Exception e) { Status("无法读取系统音色 · " + e.Message); }
        }

        void StopAudio()
        {
            ++narration;
            if (narrator != null) { narrator.Dispose(); narrator = null; }
            if (player != null) { player.Stop(); player.Dispose(); player = null; }
        }

        async void Narrate(string text)
        {
            if (CloudVoice && !options.LocalVoice) {
                StopAudio();
                int ticket = narration;
                try {
                    var child = narrator = new Worker();
                    var wav = new MemoryStream();
                    await child.Submit(new { voice = "speak", text, speaker = Box("CloudVoice").Text, speed = 1 + Speed / 10.0 });
                    if (ticket != narration) return;
                    int code = await child.Read(msg => {
                        if (ticket != narration) return;
                        if ((string)msg["type"] != "wav") throw new InvalidOperationException((string)msg["text"]);
                        byte[] chunk = Convert.FromBase64String((string)msg["data"]);
                        wav.Write(chunk, 0, chunk.Length);
                    });
                    if (ticket != narration) return;
                    if (code != 0 || wav.Length == 0) throw new IOException();
                    wav.Position = 0;
                    player = new SoundPlayer(wav);
                    player.Play();
                    return;
                } catch (Exception) {
                    if (ticket != narration) return;
                    Status("云朗读不可用，已切回系统朗读。请检查 OpenAI 密钥及用量。");
                    Box("OutputEngine").SelectedIndex = 0;
                } finally {
                    if (ticket == narration && narrator != null) { narrator.Dispose(); narrator = null; }
                }
            }
            try {
                if (speaker == null) speaker = new SpeechSynthesizer();
                if (defaultVoice == null) defaultVoice = speaker.Voice.Name;
                string voice = (string)Choice("SystemVoice") ?? defaultVoice;
                if (voice != speaker.Voice.Name) speaker.SelectVoice(voice);
                speaker.Rate = Speed;
                speaker.SpeakAsync(text);
            } catch (Exception e) {
                Get<CheckBox>("Speak").IsChecked = false;
                Status("无法启用系统朗读 · " + e.Message);
            }
        }
        string defaultVoice;
    }
}
