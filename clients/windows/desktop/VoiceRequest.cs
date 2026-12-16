using System;
using System.Text;

namespace Freefall
{
    // Only the unedited transcript of a fresh push-to-talk gesture can submit.
    public sealed class VoiceRequest
    {
        readonly bool enabled;
        readonly StringBuilder transcript = new StringBuilder();

        public VoiceRequest(bool enabled, string initial)
        {
            this.enabled = enabled && String.IsNullOrEmpty(initial);
        }

        public string Preview { get; set; }
        public bool Incomplete { get { return rejected || !String.IsNullOrWhiteSpace(Preview); } }
        bool rejected;

        public void Append(string words)
        {
            Preview = null;
            transcript.Append(words);
        }

        public void Reject()
        {
            Preview = null;
            rejected = true;
        }

        public bool CanSubmit(string current, bool released)
        {
            return enabled && released && !Incomplete && !String.IsNullOrWhiteSpace(current) &&
                String.Equals(current, transcript.ToString(), StringComparison.Ordinal);
        }
    }
}
