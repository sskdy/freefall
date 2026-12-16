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

        public void Append(string words) { transcript.Append(words); }

        public bool CanSubmit(string current, bool released)
        {
            return enabled && released && !String.IsNullOrWhiteSpace(current) &&
                String.Equals(current, transcript.ToString(), StringComparison.Ordinal);
        }
    }
}
