using System.Collections.Generic;
using Mk.UnityAgentBridge.Editor.Contracts;
using Mk.UnityAgentBridge.Editor.Interaction;
using Mk.UnityAgentBridge.Editor.Json;
using NUnit.Framework;
using UnityEngine;
using UnityEngine.LowLevel;
using UnityEngine.PlayerLoop;

namespace Mk.UnityAgentBridge.Editor.Tests.Interaction
{
    public sealed class RealtimeGestureDriverTests
    {
        private sealed class Pointer : IGameViewPointerBackend, IGameViewPointerDevice
        {
            public string Name => "test";
            public bool IsCurrent { get; set; } = true;
            public int Opened, Disposed;
            public bool FailToDispose;
            public readonly List<(Vector2 point, bool down)> Events = new();
            public IGameViewPointerDevice Open() { Opened++; return this; }
            public void Send(Vector2 position, bool pressed) => Events.Add((position, pressed));
            public void Dispose()
            {
                Disposed++;
                if (FailToDispose) throw new System.InvalidOperationException();
            }
        }

        private static RealtimeGestureDriver.Observation Observe(int frame, int tick) =>
            new RealtimeGestureDriver.Observation(frame, tick, new Vector2(frame, 10));
        private static RealtimeGestureDriver Start(Pointer pointer) =>
            new RealtimeGestureDriver(pointer, 1000, 1020, 7, Observe(1, 1000));
        private static bool Fresh(long capture, long now) => now - capture >= 0 && now - capture <= 100;

        [Test]
        public void InstallsImmediatelyBeforeTheUniquePlayerInputPhaseAndRemovesOnlyItsOwnHook()
        {
            var loop = PlayerLoop.GetDefaultPlayerLoop();
            Assert.That(RealtimeGestureController.RemoveInputHook(ref loop), Is.False);
            Assert.That(RealtimeGestureController.InstallInputHook(ref loop), Is.True);
            var before = System.Array.Find(loop.subSystemList, item => item.type == typeof(PreUpdate)).subSystemList;
            var index = System.Array.FindIndex(before, item => item.type == typeof(PreUpdate.NewInputUpdate));
            Assert.That(index, Is.GreaterThan(0));
            Assert.That(before[index - 1].updateDelegate, Is.Not.Null);
            Assert.That(RealtimeGestureController.InstallInputHook(ref loop), Is.False);
            Assert.That(RealtimeGestureController.RemoveInputHook(ref loop), Is.True);
            var after = System.Array.Find(loop.subSystemList, item => item.type == typeof(PreUpdate)).subSystemList;
            Assert.That(after.Length, Is.EqualTo(before.Length - 1));
            Assert.That(after[index - 1].type, Is.EqualTo(typeof(PreUpdate.NewInputUpdate)));
        }

        [Test]
        public void OnlyNewestUnconsumedObservationIsSentOnOneNewPlayerFrame()
        {
            var pointer = new Pointer();
            var run = Start(pointer);
            Assert.That(run.TryOffer(Observe(2, 1025)), Is.True);
            Assert.That(run.TryOffer(Observe(3, 1030)), Is.True);
            Assert.That(run.TryOffer(Observe(3, 1030)), Is.False);
            Assert.That(run.TryOffer(Observe(4, 1020)), Is.False);
            Assert.That(run.Step(1035, 7, Fresh), Is.False);
            Assert.That(run.Step(1036, 8, Fresh), Is.True);
            Assert.That(run.TryOffer(Observe(4, 1035)), Is.True);
            Assert.That(run.Step(1037, 8, Fresh), Is.False);
            Assert.That(run.Step(1045, 9, Fresh), Is.True);
            Assert.That(run.Step(1055, 10, Fresh), Is.False);
            Assert.That(pointer.Events, Is.EqualTo(new[] { (new Vector2(3, 10), true), (new Vector2(4, 10), true) }));
            Assert.That(pointer.Opened, Is.EqualTo(1));
            Assert.That(run.Superseded, Is.EqualTo(2));
            Assert.That(run.LastQueuedFrame, Is.EqualTo(4));
            Assert.That(run.LastQueuedTick, Is.EqualTo(1045));
        }

        [Test]
        public void ReleaseDropsPendingMoveAndReservesDeviceThroughConsumptionFrames()
        {
            var pointer = new Pointer();
            var run = Start(pointer);
            Assert.That(run.Step(1036, 8, Fresh), Is.True);
            Assert.That(run.TryOffer(Observe(2, 1034)), Is.True);
            run.RequestRelease();
            Assert.That(run.TryOffer(Observe(3, 1040)), Is.False);
            Assert.That(run.Step(1042, 8, Fresh), Is.False);
            Assert.That(run.Step(1050, 9, Fresh), Is.True);
            Assert.That(run.ReleaseQueued, Is.True);
            Assert.That(run.Step(1060, 10, Fresh), Is.False);
            Assert.That(pointer.Disposed, Is.Zero);
            Assert.That(run.Step(1070, 11, Fresh), Is.False);
            Assert.That(pointer.Events, Is.EqualTo(new[] { (new Vector2(1, 10), true), (new Vector2(1, 10), false) }));
            Assert.That(pointer.Disposed, Is.EqualTo(1));
            Assert.That(run.DeviceRemoved && run.Finished, Is.True);
            run.Finish("overwritten");
            Assert.That(run.Error, Is.Null);
            Assert.That(pointer.Disposed, Is.EqualTo(1));
        }

        [Test]
        public void ReleaseBeforeFirstPlayerFrameCreatesNoDevice()
        {
            var pointer = new Pointer();
            var run = Start(pointer);
            run.RequestRelease();
            Assert.That(run.Step(1040, 8, Fresh), Is.False);
            Assert.That(run.Finished && run.DeviceRemoved, Is.True);
            Assert.That(run.ReleaseQueued, Is.False);
            Assert.That(pointer.Opened, Is.Zero);
        }

        [Test]
        public void OldFrameAtDispatchDoesNotProducePlayerInput()
        {
            var pointer = new Pointer();
            var run = Start(pointer);
            Assert.That(run.Step(1101, 8, Fresh), Is.False);
            Assert.That(run.Error, Is.EqualTo("vision_frame_stale"));
            Assert.That(pointer.Events, Is.Empty);
            Assert.That(pointer.Opened, Is.Zero);
        }

        [Test]
        public void OneExpiredMoveNeverDispatchesAndOnlyANewObservationCanResumeTheHold()
        {
            var pointer = new Pointer();
            var run = Start(pointer);
            Assert.That(run.Step(1036, 8, Fresh), Is.True);
            Assert.That(run.TryOffer(Observe(2, 1030)), Is.True);
            Assert.That(run.Step(1131, 9, Fresh), Is.False);
            Assert.That(run.Expired, Is.EqualTo(1));
            Assert.That(run.Finished, Is.False);
            Assert.That(run.LastQueuedFrame, Is.EqualTo(1));
            Assert.That(run.TryOffer(Observe(2, 1130)), Is.False);
            Assert.That(run.TryOffer(Observe(3, 1139)), Is.True);
            Assert.That(run.Step(1148, 10, Fresh), Is.True);
            Assert.That(pointer.Events, Is.EqualTo(new[] { (new Vector2(1, 10), true), (new Vector2(3, 10), true) }));
        }

        [TestCase("gesture_frame_stalled")]
        [TestCase("pointer_device_changed")]
        [TestCase("gesture_context_changed")]
        [TestCase("vision_control_observation_timeout")]
        public void SafetyAbortCannotReplayPendingMoveOrQueueAtOldPosition(string code)
        {
            var pointer = new Pointer();
            var run = Start(pointer);
            run.Step(1036, 8, Fresh);
            if (code != "vision_control_observation_timeout")
                Assert.That(run.TryOffer(Observe(2, 1030)), Is.True);
            if (code == "gesture_frame_stalled") run.Step(1161, 9, Fresh);
            else if (code == "pointer_device_changed") { pointer.IsCurrent = false; run.Step(1040, 9, Fresh); }
            else if (code == "vision_control_observation_timeout")
            {
                run.Step(1100, 9, Fresh);
                run.Step(1160, 10, Fresh);
            }
            else run.Finish(code);
            Assert.That(run.Error, Is.EqualTo(code));
            Assert.That(run.TryOffer(Observe(3, 1161)), Is.False);
            Assert.That(pointer.Events.Count, Is.EqualTo(1));
            Assert.That(pointer.Disposed, Is.EqualTo(1));
            Assert.That(run.ReleaseQueued, Is.False);
            Assert.That(run.DeviceRemoved, Is.True);
        }

        [Test]
        public void RepeatedValidObservationsCannotExtendHardHoldLimit()
        {
            var pointer = new Pointer();
            var run = Start(pointer);
            run.Step(1036, 8, Fresh);
            for (int i = 1; i < 300; i++)
            {
                int now = 1020 + i * 100;
                Assert.That(run.TryOffer(Observe(i + 1, now - 1)), Is.True);
                Assert.That(run.Step(now, i + 8, Fresh), Is.True);
            }
            Assert.That(run.Step(31020, 308, Fresh), Is.False);
            Assert.That(run.Error, Is.EqualTo("vision_control_hold_expired"));
            Assert.That(pointer.Disposed, Is.EqualTo(1));
        }

        [Test]
        public void DisposalErrorIsNotReportedAsCleanRemoval()
        {
            var pointer = new Pointer { FailToDispose = true };
            var run = Start(pointer);
            run.Step(1036, 8, Fresh);
            run.Finish("gesture_cancelled");
            Assert.That(run.Error, Is.EqualTo("pointer_release_failed"));
            Assert.That(run.DeviceRemoved, Is.False);
        }

        [TestCase("0", "0", true, 0, 479)]
        [TestCase("1", "1", true, 639, 0)]
        [TestCase("-0.1", "0", false, 0, 0)]
        [TestCase("0", "1.01", false, 0, 0)]
        [TestCase("\"1\"", "0", false, 0, 0)]
        public void PointIsBoundedAndConvertedFromTopLeft(string x, string y, bool valid, int px, int py)
        {
            var body = JsonParser.Parse("{\"x\":" + x + ",\"y\":" + y + "}");
            Assert.That(RealtimeGestureController.TryPosition(body, new Vector2Int(640, 480), out var point),
                Is.EqualTo(valid));
            if (valid) Assert.That(point, Is.EqualTo(new Vector2(px, py)));
        }
    }
}
