using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.Linq;
using Mk.UnityAgentBridge.Editor.Contracts;
using Mk.UnityAgentBridge.Editor.Json;
using Mk.UnityAgentBridge.Editor.Interaction;
using Mk.UnityAgentBridge.Editor.Routing;
using UnityEditor;
using UnityEngine;

namespace Mk.UnityAgentBridge.Editor.Capture
{
    internal static class RealtimeVisionController
    {
        private const int IdleMs = 10000;
        private const int GrantSlots = 6;
        private const int GestureAgeMs = 100;
        private const int ControlFeedAgeMs = 90;
        private static readonly FrameGrantQueue Grants = new FrameGrantQueue();

        internal sealed class FrameGrant
        {
            internal readonly string Stream, Token;
            internal readonly long Id, Epoch, CapturedTick;
            internal readonly int Width, Height;
            internal bool Used;

            internal FrameGrant(string stream, GameViewFrameSampler.Frame frame)
            {
                Stream = stream;
                Token = Guid.NewGuid().ToString("N");
                Id = frame.Id;
                Epoch = frame.Epoch;
                CapturedTick = frame.CapturedTick;
                Width = frame.ReferenceWidth;
                Height = frame.ReferenceHeight;
            }
        }
        internal sealed class FrameGrantQueue
        {
            private readonly Queue<FrameGrant> issued = new Queue<FrameGrant>();
            private long lastConsumed;

            internal FrameGrant Offer(string stream, GameViewFrameSampler.Frame frame)
            {
                foreach (var item in issued)
                    if (item.Stream == stream && item.Id == frame.Id && item.Epoch == frame.Epoch)
                        return item;
                if (issued.Count == GrantSlots) issued.Dequeue();
                var grant = new FrameGrant(stream, frame);
                issued.Enqueue(grant);
                return grant;
            }

            internal FrameGrant Consume(string stream, string token, int width, int height,
                Func<FrameGrant, bool> isEligible)
            {
                foreach (var grant in issued)
                {
                    if (grant.Stream != stream || grant.Token != token || grant.Used || grant.Id <= lastConsumed ||
                        grant.Width != width || grant.Height != height || !isEligible(grant))
                        continue;
                    grant.Used = true;
                    lastConsumed = grant.Id;
                    return grant;
                }
                return null;
            }

            internal void Clear()
            {
                issued.Clear();
                lastConsumed = 0;
            }
        }

        private static string streamId, sessionId, previewScope;
        private static long touched, sessionLifetime;
        internal static bool AllowsFrames(BridgeProjectConfig.Settings settings) =>
            settings.RealtimeVisionEnabled && settings.ScreenshotCapture.Enabled &&
            settings.ScreenshotCapture.AllowAgentRequest &&
            string.Equals(settings.ScreenshotCapture.AgentImageAccess, "allow", StringComparison.Ordinal);

        private static bool Allowed()
        {
            try { return AllowsFrames(BridgeProjectConfig.Load()); }
            catch (Exception) { return false; }
        }

        internal static object Status(IBridgeServiceResolver services)
        {
            var backends = services.GetAll<IGameViewPointerBackend>().OfType<IRealtimeGameViewPointerBackend>()
                .Where(item => item.SupportsDynamicDelivery).Select(item => item.Name).ToArray();
            bool allowed = Allowed();
            bool focused = GameViewGestureRunner.TryTarget(out _, out string reason);
            bool busy = streamId != null || GameViewGestureRunner.IsActive || InteractionGestureRunner.IsActive;
            if (!allowed) reason = "vision_not_allowed";
            else if (!SystemInfo.supportsAsyncGPUReadback) reason = "async_readback_unavailable";
            else if (backends.Length == 0) reason = "pointer_backend_unavailable";
            else if (busy) reason = "vision_busy";
            else if (focused) reason = null;
            var reply = JsonValue.NewObject();
            var names = JsonValue.NewArray();
            foreach (string name in backends) names.Add(JsonValue.FromString(name));
            reply["ok"] = true;
            reply["ready"] = reason == null;
            reply["reason"] = reason == null ? JsonValue.Null : JsonValue.FromString(reason);
            reply["imageAccessAllowed"] = allowed;
            reply["continuousBackends"] = names;
            reply["sessionActive"] = SessionService.HasActiveSession;
            reply["streamActive"] = streamId != null && HasOwner();
            reply["asyncReadback"] = SystemInfo.supportsAsyncGPUReadback;
            return reply;
        }

        internal static object Start(BridgeRequestContext ctx)
        {
            if (!Allowed())
                return BridgeResponse.Failure("vision_not_allowed", "须在工程配置中显式启用实时视觉并允许 Agent 读取画面");
            var body = ctx.Body;
            if (body == null || string.IsNullOrEmpty(body.GetString("sessionId")))
                return BridgeResponse.Failure("invalid_argument", "须指定当前 Bridge 会话");
            if (!SessionService.HasActiveSession || SessionService.CurrentSessionId != body.GetString("sessionId"))
                return BridgeResponse.Failure("vision_session_changed", "实时帧必须绑定当前 Bridge 会话");
            if (!GameViewSurface.TrySampleFocused(out _, out var reason))
                return BridgeResponse.Failure(reason, "需要前台主 Game View");
            if (streamId != null)
                return BridgeResponse.Failure("vision_busy", "此 Editor 已有实时帧会话");
            if (!body.TryGetLong("longEdge", out var size) || size < 64 || size > 640 ||
                !body.TryGetLong("fps", out var fps) || fps < 1 || fps > 30)
                return BridgeResponse.Failure("invalid_argument", "长边限 64–640 像素，采样限 1–30 FPS");
            var error = GameViewFrameSampler.Start((int)size, (int)fps);
            if (error != null)
                return BridgeResponse.Failure(error, "当前视口无法开启实时采样");

            sessionId = SessionService.CurrentSessionId;
            if (previewScope == null || sessionLifetime != SessionService.Lifetime)
                previewScope = Guid.NewGuid().ToString("N");
            sessionLifetime = SessionService.Lifetime;
            streamId = Guid.NewGuid().ToString("N");
            touched = Stopwatch.GetTimestamp();
            EditorApplication.update += CheckLease;
            var reply = JsonValue.NewObject();
            reply["ok"] = true;
            reply["sessionId"] = sessionId;
            reply["streamId"] = streamId;
            return reply;
        }

        internal static object Latest(BridgeRequestContext ctx)
        {
            string requested = ctx.Request?.Headers["X-Vision-Stream"] ?? ctx.GetQuery("streamId");
            if (streamId == null || requested != streamId)
                return BridgeResponse.Failure("vision_stream_closed", "实时帧会话不存在或已结束");
            if (!HasOwner())
            {
                Close();
                return BridgeResponse.Failure("vision_session_changed", "Bridge 会话已改变");
            }
            if (!Allowed())
            {
                Close();
                return BridgeResponse.Failure("vision_not_allowed", "实时帧权限已撤销");
            }
            if (!GameViewSurface.TrySampleFocused(out _, out var reason) || EditorApplication.isPaused)
                return BridgeResponse.Failure(reason ?? "game_view_paused", "Game View 无当前可用帧");
            if (!long.TryParse(ctx.GetQuery("after", "0"), NumberStyles.None, CultureInfo.InvariantCulture, out var after))
                return BridgeResponse.Failure("invalid_argument", "after 必须是非负帧序号");
            touched = Stopwatch.GetTimestamp();
            var frame = GameViewFrameSampler.LatestForCurrentContext();
            // Keep a transport/dispatch margin for control consumers; observation-only clients can inspect older frames.
            if (frame == null || frame.Id <= after)
                return BridgeResponse.Success("vision_no_new_frame", "暂无更新的合格帧");
            if (ctx.GetQuery("intent") == "control" &&
                GameViewFrameSampler.AgeMs(frame.CapturedTick, Stopwatch.GetTimestamp()) > ControlFeedAgeMs)
            {
                // Keep the v1 no-frame result for older clients. Diagnostics must not issue a grant.
                var reply = JsonValue.NewObject();
                reply["ok"] = true;
                reply["code"] = "vision_no_new_frame";
                reply["reason"] = "control_frame_too_old";
                return reply;
            }
            var headers = PixelHeaders(frame);
            headers["X-Vision-Frame-Ref"] = Grants.Offer(streamId, frame).Token;
            return new BridgeBinaryResponse(frame.Rgba, headers);
        }

        internal static object Preview(BridgeRequestContext ctx)
        {
            string requested = ctx.GetQuery("sessionId");
            string expectedScope = ctx.GetQuery("scope");
            if (streamId == null || !HasOwner() || sessionId != requested ||
                (!string.IsNullOrEmpty(expectedScope) && expectedScope != previewScope))
                return BridgeResponse.Failure("vision_preview_unavailable", "本会话没有正在运行的实时预览");
            if (!Allowed())
                return BridgeResponse.Failure("vision_not_allowed", "本会话未允许读取实时画面");
            if (!GameViewGestureRunner.TryTarget(out _, out string reason))
                return BridgeResponse.Failure(reason, GameViewGestureRunner.RejectionMessage(reason));
            if (!long.TryParse(ctx.GetQuery("after", "0"), NumberStyles.None, CultureInfo.InvariantCulture, out var after))
                return BridgeResponse.Failure("invalid_argument", "after 必须是非负帧序号");
            var frame = GameViewFrameSampler.LatestForCurrentContext();
            if (frame == null || frame.Id <= after)
                return BridgeResponse.Success("vision_no_new_frame", "暂无更新的合格帧");
            var headers = PixelHeaders(frame);
            headers["X-Vision-View-Scope"] = previewScope;
            headers["X-Vision-Player-Frame"] = Number(frame.PlayerFrame);
            headers["X-Vision-Age-Ms"] = Number((long)Math.Ceiling(
                GameViewFrameSampler.AgeMs(frame.CapturedTick, Stopwatch.GetTimestamp())));
            RealtimeGestureController.DescribePreviewDispatch(streamId, frame, headers);
            // No one-shot frame grant, and no touch of the producer lease.
            return new BridgeBinaryResponse(frame.Rgba, headers, isPreview: true);
        }

        private static Dictionary<string, string> PixelHeaders(GameViewFrameSampler.Frame frame) =>
            new Dictionary<string, string>
            {
                ["X-Vision-Format"] = "rgba8-top-left-v1",
                ["X-Vision-Frame"] = Number(frame.Id),
                ["X-Vision-Epoch"] = Number(frame.Epoch),
                ["X-Vision-Captured-Tick"] = Number(frame.CapturedTick),
                ["X-Vision-Published-Tick"] = Number(frame.PublishedTick),
                ["X-Vision-Served-Tick"] = Number(Stopwatch.GetTimestamp()),
                ["X-Vision-Clock-Hz"] = Number(Stopwatch.Frequency),
                ["X-Vision-Width"] = Number(frame.Width),
                ["X-Vision-Height"] = Number(frame.Height),
                ["X-Vision-Reference-Width"] = Number(frame.ReferenceWidth),
                ["X-Vision-Reference-Height"] = Number(frame.ReferenceHeight),
            };

        internal static FrameGrant Consume(JsonValue body, int width, int height)
        {
            if (streamId == null || body?.GetString("streamId") != streamId || !Allowed())
                return null;
            return Grants.Consume(streamId, body.GetString("frameRef"), width, height,
                grant => CanDispatch(grant, true));
        }

        internal static bool IsFreshForGesture(long capturedTick, long now)
        {
            double age = GameViewFrameSampler.AgeMs(capturedTick, now);
            return capturedTick > 0 && age >= 0 && age <= GestureAgeMs;
        }

        internal static bool CanDispatch(FrameGrant grant, bool first)
        {
            if (streamId == null || grant.Stream != streamId || !HasOwner() || !Allowed() ||
                !GameViewFrameSampler.IsCurrentEpoch(grant.Epoch))
                return false;
            return !first || IsFreshForGesture(grant.CapturedTick, Stopwatch.GetTimestamp());
        }

        internal static bool OwnsStream(string stream) => streamId != null && streamId == stream
            && HasOwner() && Allowed();

        internal static bool MatchesLiveControlFrame(FrameGrant grant, GameViewSurface.GestureTarget target) =>
            streamId != null && grant.Stream == streamId && HasOwner() &&
            GameViewFrameSampler.MatchesSampledTarget(grant.Epoch, target);

        internal static object Stop(BridgeRequestContext ctx)
        {
            if (streamId == null || ctx.Body?.GetString("streamId") != streamId)
                return BridgeResponse.Failure("vision_stream_closed", "实时帧会话不存在或已结束");
            Close();
            return BridgeResponse.Success("vision_stopped", "已停止并清空实时帧");
        }

        private static bool HasOwner() => SessionService.HasActiveSession && SessionService.CurrentSessionId == sessionId
            && SessionService.Lifetime == sessionLifetime;
        private static string Number(long value) => value.ToString(CultureInfo.InvariantCulture);

        private static void CheckLease()
        {
            if (!HasOwner() || !EditorApplication.isPlaying ||
                GameViewFrameSampler.AgeMs(touched, Stopwatch.GetTimestamp()) >= IdleMs)
                Close();
        }

        internal static void Close()
        {
            if (streamId == null) return;
            RealtimeGestureController.StreamClosed(streamId);
            streamId = sessionId = null;
            Grants.Clear();
            EditorApplication.update -= CheckLease;
            GameViewFrameSampler.Stop();
        }
    }
}
