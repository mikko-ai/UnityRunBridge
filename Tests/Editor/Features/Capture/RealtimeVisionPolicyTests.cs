using System;
using System.Diagnostics;
using System.IO;
using Mk.UnityAgentBridge.Editor.Capture;
using Mk.UnityAgentBridge.Editor.Routing;
using NUnit.Framework;
using UnityEngine;

namespace Mk.UnityAgentBridge.Editor.Tests.Capture
{
    public sealed class RealtimeVisionPolicyTests
    {
        [Test]
        public void DefaultAndScreenshotDenialsCannotEnableTheFrameStream()
        {
            Assert.That(RealtimeVisionController.AllowsFrames(BridgeProjectConfig.Settings.Default()), Is.False);
            var settings = BridgeProjectConfig.FromJson("{\"capture\":{\"realtime\":{\"enabled\":true}}}");
            Assert.That(RealtimeVisionController.AllowsFrames(settings), Is.True);

            settings.ScreenshotCapture.AllowAgentRequest = false;
            Assert.That(RealtimeVisionController.AllowsFrames(settings), Is.False);
            settings.ScreenshotCapture.AllowAgentRequest = true;
            settings.ScreenshotCapture.Enabled = false;
            Assert.That(RealtimeVisionController.AllowsFrames(settings), Is.False);
            settings.ScreenshotCapture.Enabled = true;
            settings.ScreenshotCapture.AgentImageAccess = "deny";
            Assert.That(RealtimeVisionController.AllowsFrames(settings), Is.False);
        }

        [Test]
        public void LatestAndStopRejectUnknownLeaseWithoutDisclosingFrames()
        {
            var context = BridgeRequestContext.ForTests(rawBody: "{\"streamId\":\"wrong\"}");
            Assert.That(((BridgeResponse)RealtimeVisionController.Latest(context)).code, Is.EqualTo("vision_stream_closed"));
            Assert.That(((BridgeResponse)RealtimeVisionController.Stop(context)).code, Is.EqualTo("vision_stream_closed"));
            Assert.That(((BridgeResponse)RealtimeVisionController.Preview(context)).code, Is.EqualTo("vision_preview_unavailable"));
        }
        private static GameViewFrameSampler.Frame Frame(long id) =>
            new GameViewFrameSampler.Frame(id, 1, 30, 123, 124, 1, 1, new Vector2Int(640, 480), new byte[4]);

        [Test]
        public void FrameAuthorizationIsScopedOneShotMonotonicAndCannotResurrectOnReissue()
        {
            var grants = new RealtimeVisionController.FrameGrantQueue();
            var old = grants.Offer("lease", Frame(1));
            var next = grants.Offer("lease", Frame(2));
            Assert.That(grants.Consume("lease", next.Token, 480, 640, _ => true), Is.Null);
            Assert.That(grants.Consume("another", next.Token, 640, 480, _ => true), Is.Null);
            Assert.That(grants.Consume("lease", next.Token, 640, 480, _ => false), Is.Null);
            Assert.That(grants.Consume("lease", next.Token, 640, 480, _ => true), Is.SameAs(next));
            Assert.That(grants.Offer("lease", Frame(2)), Is.SameAs(next));
            Assert.That(grants.Consume("lease", next.Token, 640, 480, _ => true), Is.Null);
            Assert.That(grants.Consume("lease", old.Token, 640, 480, _ => true), Is.Null);
            grants.Clear();
            Assert.That(grants.Consume("lease", next.Token, 640, 480, _ => true), Is.Null);
        }

        [Test]
        public void FrameGrantBufferEvictsOldest()
        {
            var grants = new RealtimeVisionController.FrameGrantQueue();
            var first = grants.Offer("lease", Frame(1));
            for (int i = 2; i <= 7; i++) grants.Offer("lease", Frame(i));
            Assert.That(grants.Consume("lease", first.Token, 640, 480, _ => true), Is.Null);
        }

        [TestCase(-1, false)]
        [TestCase(99, true)]
        [TestCase(100, true)]
        [TestCase(101, false)]
        public void GestureAgeLimitIsReusedAtAcceptanceAndDispatch(int milliseconds, bool expected)
        {
            long now = Stopwatch.Frequency;
            Assert.That(RealtimeVisionController.IsFreshForGesture(
                now - Stopwatch.Frequency * milliseconds / 1000, now), Is.EqualTo(expected));
        }

        [Test]
        public void RestartingTheSameSessionIdChangesItsLifetime()
        {
            Assert.That(SessionService.HasActiveSession, Is.False);
            var id = Guid.NewGuid().ToString("N");
            var folder = Path.Combine(Directory.GetCurrentDirectory(), ".unity-agent", "sessions", id);
            try
            {
                Assert.That(SessionService.StartSession(id, folder, requireIdleSession: true).ok, Is.True);
                long first = SessionService.Lifetime;
                Assert.That(SessionService.EndSession(id).ok, Is.True);
                Assert.That(SessionService.StartSession(id, folder, requireIdleSession: true).ok, Is.True);
                Assert.That(SessionService.Lifetime, Is.GreaterThan(first));
            }
            finally
            {
                SessionService.EndSession(id);
                if (Directory.Exists(folder)) Directory.Delete(folder, true);
            }
        }
    }
}
