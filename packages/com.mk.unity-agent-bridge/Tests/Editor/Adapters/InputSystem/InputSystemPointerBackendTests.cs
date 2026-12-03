using Mk.UnityAgentBridge.Editor.Contracts;
using Mk.UnityAgentBridge.Editor.Routing;
using NUnit.Framework;
using UnityEngine;
using UnityEngine.InputSystem;
using UnityEngine.InputSystem.LowLevel;

namespace Mk.UnityAgentBridge.Editor.Adapters.InputSystem.Tests
{
    /// <summary>Input System Adapter：指针后端 Priority=200（高于 Legacy）。</summary>
    public sealed class InputSystemPointerBackendTests
    {
        [Test]
        public void RegisterServices_ExposesPointerBackendWithPriority200()
        {
            BridgeRuntime runtime = new BridgeRuntime();
            new InputSystemBridgeAdapter().RegisterServices(runtime.Services);

            Assert.IsTrue(runtime.Services.TryGet(out IPointerInputBackend backend));
            Assert.AreEqual(200, backend.Priority);
            Assert.IsFalse(backend.TryGetPointerDown(out Vector2 _));
            Assert.IsFalse(backend.TryGetPointerUp(out Vector2 _));
            Assert.IsTrue(runtime.Services.TryGet(out IGameViewPointerBackend player));
            Assert.AreEqual("input-system", player.Name);
        }

        [Test]
        public void ContinuousDeliveryRequiresDynamicInputUpdates()
        {
            var settings = UnityEngine.InputSystem.InputSystem.settings;
            var previous = settings.updateMode;
            try
            {
                var backend = new InputSystemGameViewPointer();
                settings.updateMode = InputSettings.UpdateMode.ProcessEventsInDynamicUpdate;
                Assert.That(backend.SupportsDynamicDelivery, Is.True);
                settings.updateMode = InputSettings.UpdateMode.ProcessEventsInFixedUpdate;
                Assert.That(backend.SupportsDynamicDelivery, Is.False);
                settings.updateMode = InputSettings.UpdateMode.ProcessEventsManually;
                Assert.That(backend.SupportsDynamicDelivery, Is.False);
            }
            finally
            {
                settings.updateMode = previous;
            }
        }

        [Test]
        public void PlayerPointerQueuesMotionAndReleaseAndDoesNotLeaveItsDevice()
        {
            var prior = UnityEngine.InputSystem.InputSystem.AddDevice<Mouse>("PointerTestPrior");
            try
            {
                using (var pointer = new InputSystemGameViewPointer().Open())
                {
                    pointer.Send(new Vector2(40, 60), true);
                    UnityEngine.InputSystem.InputSystem.Update();
                    Assert.That(pointer.IsCurrent, Is.True);
                    Assert.That(Mouse.current.leftButton.isPressed, Is.True);
                    pointer.Send(new Vector2(90, 60), true);
                    UnityEngine.InputSystem.InputSystem.Update();
                    Assert.That(Mouse.current.position.ReadValue(), Is.EqualTo(new Vector2(90, 60)));
                    pointer.Send(new Vector2(90, 60), false);
                    UnityEngine.InputSystem.InputSystem.Update();
                    Assert.That(Mouse.current.leftButton.isPressed, Is.False);
                }
                Assert.That(Mouse.current, Is.SameAs(prior));
            }
            finally
            {
                UnityEngine.InputSystem.InputSystem.RemoveDevice(prior);
            }
        }

        [Test]
        public void PlayerPointerDoesNotOpenWhileTheExistingMouseIsHeld()
        {
            var existing = UnityEngine.InputSystem.InputSystem.AddDevice<Mouse>("PointerExisting");
            try
            {
                UnityEngine.InputSystem.InputSystem.QueueStateEvent(existing,
                    new MouseState { position = new Vector2(64, 90) }.WithButton(MouseButton.Left, true));
                UnityEngine.InputSystem.InputSystem.Update();
                int registered = UnityEngine.InputSystem.InputSystem.devices.Count;
                Assert.That(Mouse.current, Is.SameAs(existing));
                Assert.That(existing.leftButton.isPressed, Is.True);
                Assert.Throws<System.InvalidOperationException>(() => new InputSystemGameViewPointer().Open());
                Assert.That(UnityEngine.InputSystem.InputSystem.devices.Count, Is.EqualTo(registered));
                Assert.That(existing.leftButton.isPressed, Is.True);
            }
            finally
            {
                UnityEngine.InputSystem.InputSystem.RemoveDevice(existing);
            }
        }

        [Test]
        public void PlayerPointerStopsOwningInputWhenAnotherMouseTakesOver()
        {
            var existing = UnityEngine.InputSystem.InputSystem.AddDevice<Mouse>("PointerExisting");
            try
            {
                Mouse virtualMouse;
                using (var pointer = new InputSystemGameViewPointer().Open())
                {
                    pointer.Send(new Vector2(40, 60), true);
                    UnityEngine.InputSystem.InputSystem.Update();
                    virtualMouse = Mouse.current;
                    Assert.That(virtualMouse, Is.Not.SameAs(existing));
                    Assert.That(virtualMouse.leftButton.isPressed, Is.True);
                    UnityEngine.InputSystem.InputSystem.QueueStateEvent(existing,
                        new MouseState { position = new Vector2(123, 45) }.WithButton(MouseButton.Left, true));
                    UnityEngine.InputSystem.InputSystem.Update();
                    Assert.That(Mouse.current, Is.SameAs(existing));
                    Assert.That(pointer.IsCurrent, Is.False);
                }
                Assert.That(virtualMouse.added, Is.False);
                Assert.That(Mouse.current, Is.SameAs(existing));
                Assert.That(existing.leftButton.isPressed, Is.True);
                Assert.That(existing.position.ReadValue(), Is.EqualTo(new Vector2(123, 45)));
            }
            finally
            {
                UnityEngine.InputSystem.InputSystem.RemoveDevice(existing);
            }
        }
    }
}
