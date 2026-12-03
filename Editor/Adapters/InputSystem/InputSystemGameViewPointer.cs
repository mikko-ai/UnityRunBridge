using Mk.UnityAgentBridge.Editor.Contracts;
using UnityEngine;
using UnityEngine.InputSystem;
using UnityEngine.InputSystem.LowLevel;

namespace Mk.UnityAgentBridge.Editor.Adapters.InputSystem
{
    internal sealed class InputSystemGameViewPointer : IRealtimeGameViewPointerBackend
    {
        public string Name => "input-system";
        public bool SupportsDynamicDelivery => UnityEngine.InputSystem.InputSystem.settings?.updateMode ==
            InputSettings.UpdateMode.ProcessEventsInDynamicUpdate;
        public IGameViewPointerDevice Open()
        {
            if (Mouse.current?.leftButton.isPressed == true)
                throw new System.InvalidOperationException("A physical or existing mouse pointer is already held");
            return new Device();
        }

        private sealed class Device : IGameViewPointerDevice
        {
            private readonly Mouse previousMouse = Mouse.current;
            private readonly Mouse mouse = UnityEngine.InputSystem.InputSystem.AddDevice<Mouse>("UnityRunBridgePointer");
            private Vector2 previous;
            private bool sent;
            private bool disposed;

            public bool IsCurrent => !disposed && mouse.added && Mouse.current == mouse;

            public void Send(Vector2 playerPosition, bool pressed)
            {
                if (disposed || !mouse.added)
                    throw new System.InvalidOperationException("Virtual pointer is no longer available");
                var state = new MouseState
                {
                    position = playerPosition,
                    delta = sent ? playerPosition - previous : Vector2.zero
                };
                UnityEngine.InputSystem.InputSystem.QueueStateEvent(mouse, state.WithButton(MouseButton.Left, pressed));
                previous = playerPosition;
                sent = true;
            }

            public void Dispose()
            {
                if (disposed) return;
                disposed = true;
                // A removed device cannot leave a held control even when Play Mode no longer consumes a queued release.
                if (mouse.added)
                    UnityEngine.InputSystem.InputSystem.RemoveDevice(mouse);
                if (Mouse.current == null && previousMouse != null && previousMouse.added)
                    previousMouse.MakeCurrent();
            }
        }
    }
}
