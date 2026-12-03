using System;
using UnityEngine;

namespace Mk.UnityAgentBridge.Editor.Contracts
{
    /// <summary>Player input is distinct from direct UGUI event callbacks. No implicit fallback.</summary>
    public interface IGameViewPointerBackend
    {
        string Name { get; }
        IGameViewPointerDevice Open();
    }

    /// <summary>Opt-in for delivery immediately before the dynamic player input phase.</summary>
    public interface IRealtimeGameViewPointerBackend : IGameViewPointerBackend
    {
        bool SupportsDynamicDelivery { get; }
    }

    public interface IGameViewPointerDevice : IDisposable
    {
        bool IsCurrent { get; }
        void Send(Vector2 playerPosition, bool pressed);
    }
}
