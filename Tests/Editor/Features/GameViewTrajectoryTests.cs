using Mk.UnityAgentBridge.Editor.Interaction;
using Mk.UnityAgentBridge.Editor.Json;
using NUnit.Framework;
using UnityEngine;

namespace Mk.UnityAgentBridge.Editor.Features.Tests
{
    public sealed class GameViewTrajectoryTests
    {
        private static JsonValue Request(string points)
        {
            return JsonParser.Parse("{\"referenceWidth\":640,\"referenceHeight\":360,\"points\":" + points + "}");
        }

        [Test]
        public void SamplesInterpolatedTopLeftCoordinatesAndFreezesAtEnd()
        {
            Assert.That(GameViewTrajectory.TryRead(Request("[{\"atMs\":0,\"x\":0,\"y\":0}," +
                "{\"atMs\":200,\"x\":300,\"y\":100},{\"atMs\":500,\"x\":300,\"y\":100}]"), out var path), Is.True);
            Assert.That(path.DurationMs, Is.EqualTo(500));
            Assert.That(path.Sample(100), Is.EqualTo(new Vector2(150, 50)));
            Assert.That(path.Sample(700), Is.EqualTo(new Vector2(300, 100)));
            Assert.That(path.ToPlayer(path.Sample(100)), Is.EqualTo(new Vector2(150, 309)));
        }

        [TestCase(1, 200, 32, 0)]
        [TestCase(0, 0, 32, 0)]
        [TestCase(0, 99, 32, 0)]
        [TestCase(0, 10001, 32, 0)]
        [TestCase(0, 500, 640, 0)]
        [TestCase(0, 500, 32, 360)]
        [TestCase(0, 500, -1, 0)]
        public void RejectsInvalidTimingOrOutOfView(int start, int end, int x, int y)
        {
            var body = Request($"[{{\"atMs\":{start},\"x\":0,\"y\":0}}," +
                $"{{\"atMs\":{end},\"x\":{x},\"y\":{y}}}]");
            Assert.That(GameViewTrajectory.TryRead(body, out var path), Is.False);
            Assert.That(path, Is.Null);
        }

        [Test]
        public void GestureReferenceRejectsSameSizeInAnotherSceneSessionWindowOrSurface()
        {
            var store = new GameViewGestureReference();
            var size = new Vector2Int(640, 360);
            var rect = new Rect(0, 0, 640, 360);
            var target = new GameViewSurface.GestureTarget(size, 10, 20, rect);
            var token = store.Issue(target, "current", 100);
            Assert.That(store.Matches(token, target, "current", 100), Is.True);
            Assert.That(store.Matches(token, target, "current", 101), Is.False);
            Assert.That(store.Matches(token, target, "other", 100), Is.False);
            Assert.That(store.Matches(token, new GameViewSurface.GestureTarget(size, 11, 20, rect), "current", 100), Is.False);
            Assert.That(store.Matches(token, new GameViewSurface.GestureTarget(size, 10, 21, rect), "current", 100), Is.False);
            rect.x = 30;
            Assert.That(store.Matches(token, new GameViewSurface.GestureTarget(size, 10, 20, rect), "current", 100), Is.False);
        }

        [Test]
        public void GestureReferenceExpiresOnNewCaptureOrConsumption()
        {
            var store = new GameViewGestureReference();
            var target = new GameViewSurface.GestureTarget(new Vector2Int(640, 360), 10, 20, new Rect(0, 0, 640, 360));
            var before = store.Issue(target, "current", 100);
            var latest = store.Issue(target, "current", 100);
            Assert.That(store.Matches(before, target, "current", 100), Is.False);
            Assert.That(store.Matches(latest, target, "current", 100), Is.True);
            store.Invalidate();
            Assert.That(store.Matches(latest, target, "current", 100), Is.False);
        }

        [TestCase("game_view_application_background", "桌面前台")]
        [TestCase("game_view_not_focused", "Game 标签")]
        [TestCase("game_view_pointer_locked", "解除锁定")]
        [TestCase("game_view_paused", "取消 Unity 暂停")]
        public void RejectionExplainsTheReportedCondition(string reason, string hint)
        {
            var message = GameViewGestureRunner.RejectionMessage(reason);
            Assert.That(message, Does.Contain(hint));
            if (reason != "game_view_application_background")
                Assert.That(message, Does.Not.Contain("桌面前台"));
        }
    }
}
