using System;
using System.Collections.Concurrent;
using System.IO;

namespace Freefall
{
    // One second of 50 ms PCM blocks. Never block the UI when SAPI falls behind.
    sealed class AudioPipe : Stream
    {
        readonly BlockingCollection<byte[]> blocks = new BlockingCollection<byte[]>(20);
        byte[] current;
        int offset;
        long position;

        public void Feed(byte[] pcm)
        {
            if (!blocks.TryAdd(pcm)) throw new IOException("Windows 听写处理过慢，已停止录音");
        }

        public void Finish() { blocks.CompleteAdding(); }

        public override int Read(byte[] buffer, int start, int count)
        {
            int received = 0;
            while (received < count) {
                if (current == null) {
                    if (!blocks.TryTake(out current, System.Threading.Timeout.Infinite)) break;
                    offset = 0;
                }
                int n = Math.Min(count - received, current.Length - offset);
                Buffer.BlockCopy(current, offset, buffer, start + received, n);
                received += n;
                position += n;
                offset += n;
                if (offset == current.Length) current = null;
            }
            return received;
        }

        protected override void Dispose(bool disposing) { if (disposing) Finish(); base.Dispose(disposing); }
        public override long Position { get { return position; } set { throw new NotSupportedException(); } }
        public override long Length { get { return Int64.MaxValue; } }
        public override bool CanRead { get { return true; } }
        public override bool CanSeek { get { return false; } }
        public override bool CanWrite { get { return false; } }
        public override void Flush() { }
        public override long Seek(long offset, SeekOrigin origin) { throw new NotSupportedException(); }
        public override void SetLength(long size) { throw new NotSupportedException(); }
        public override void Write(byte[] bytes, int offset, int count) { throw new NotSupportedException(); }
    }
}
