using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;

namespace Freefall
{
    // The worker checks the model, endpoint and capture identity again before
    // including anything in the planner prompt. This copy is for the panel.
    sealed class FollowUps
    {
        readonly Dictionary<string, object> packet;
        readonly Stopwatch clock = Stopwatch.StartNew();
        readonly double cutoff;
        readonly ArrayList rows;
        readonly int mode;

        public FollowUps(Dictionary<string, object> packet, int mode)
        {
            this.mode = mode;
            this.packet = packet;
            rows = (ArrayList)packet["rows"];
            cutoff = Convert.ToDouble(packet["as_of"]) - Convert.ToDouble(packet["ttl"]);
        }

        public double Prune()
        {
            double before = cutoff + clock.Elapsed.TotalSeconds;
            while (rows.Count > 0) {
                double remaining = Convert.ToDouble(((ArrayList)rows[0])[0]) - before;
                if (remaining > 0) return remaining;
                rows.RemoveAt(0);
            }
            return 0;
        }

        public Dictionary<string, object> Request(int currentMode)
        {
            return currentMode == mode && Prune() > 0 ? packet : null;
        }

        public int Count { get { return rows.Count; } }

        public string Summary()
        {
            return String.Join("\n\n", rows.Cast<ArrayList>().Select(row => "你　" + row[1] + "\nFreefall　" + row[2]));
        }
    }
}
