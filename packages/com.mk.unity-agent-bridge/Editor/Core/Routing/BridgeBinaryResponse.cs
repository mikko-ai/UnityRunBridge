using System;
using System.Collections.Generic;

namespace Mk.UnityAgentBridge.Editor.Routing
{
    /// <summary>Immutable, bounded frame payload written outside the Editor request queue.</summary>
    internal sealed class BridgeBinaryResponse
    {
        internal const int MaxBytes = 640 * 640 * 4;
        internal readonly byte[] Bytes;
        internal readonly IReadOnlyDictionary<string, string> Headers;
        internal readonly bool IsPreview;

        internal BridgeBinaryResponse(byte[] bytes, IReadOnlyDictionary<string, string> headers, bool isPreview = false)
        {
            if (bytes == null || bytes.Length == 0 || bytes.Length > MaxBytes)
                throw new ArgumentOutOfRangeException(nameof(bytes));
            Bytes = bytes;
            Headers = headers ?? throw new ArgumentNullException(nameof(headers));
            IsPreview = isPreview;
        }
    }
}
