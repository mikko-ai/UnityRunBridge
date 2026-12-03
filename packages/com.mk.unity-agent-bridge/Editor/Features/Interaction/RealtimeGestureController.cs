using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.Linq;
using Mk.UnityAgentBridge.Editor.Capture;
using Mk.UnityAgentBridge.Editor.Contracts;
using Mk.UnityAgentBridge.Editor.Json;
using Mk.UnityAgentBridge.Editor.Routing;
using UnityEditor;
using UnityEngine;
using UnityEngine.LowLevel;
using UnityEngine.PlayerLoop;
using UnityEngine.SceneManagement;

namespace Mk.UnityAgentBridge.Editor.Interaction
{
    internal static class RealtimeGestureController
    {
        private sealed class Run
        {
            internal string Id, Stream;
            internal GameViewSurface.GestureTarget Target;
            internal int Scene;
            internal RealtimeVisionController.FrameGrant Anchor;
            internal RealtimeGestureDriver Driver;
            internal IRealtimeGameViewPointerBackend Backend;
            internal long NextPolicyCheck;
        }

        private static Run active, terminal;
        private static bool cleanupFault;
        private sealed class InputMarker { }
        private static readonly Type InputPhase = typeof(PreUpdate.NewInputUpdate);
        internal static bool IsActive => active != null || cleanupFault;

        internal static object Command(BridgeRequestContext ctx, IBridgeServiceResolver services)
        {
            var body = ctx.Body;
            string stream = body?.GetString("streamId");
            if (!RealtimeVisionController.OwnsStream(stream))
                return BridgeResponse.Failure("vision_stream_closed", "实时控制须属于当前有效帧会话");
            string command = body.GetString("command");
            long now = Stopwatch.GetTimestamp();
            Maintain(now);

            if (command == "begin") return Begin(body, stream, services, now);
            if (command != "update" && command != "release" && command != "cancel" && command != "status")
                return BridgeResponse.Failure("invalid_argument", "未知的实时手势命令");

            string id = body.GetString("controlId");
            if (active == null || active.Id != id || active.Stream != stream)
            {
                if (terminal != null && terminal.Id == id && terminal.Stream == stream &&
                    (command == "status" || command == "release" || command == "cancel"))
                    return Snapshot(terminal);
                return BridgeResponse.Failure("vision_control_closed", "控制租约不存在或已结束；不要重放输入");
            }

            var run = active;
            if (command == "status") return Snapshot(run);
            if (command == "release")
            {
                run.Driver.RequestRelease();
                if (run.Driver.Finished) Detach();
                else EditorApplication.QueuePlayerLoopUpdate();
                return Snapshot(run);
            }
            if (command == "cancel")
            {
                End("gesture_cancelled");
                return Snapshot(run);
            }
            if (run.Driver.Releasing)
                return BridgeResponse.Failure("vision_control_closed", "正在释放，拒绝继续移动");
            if (!TryPosition(body, run.Target.Size, out var point))
                return BridgeResponse.Failure("invalid_argument", "x 和 y 必须是 Game View 左上原点的归一化坐标（0–1）");
            var grant = RealtimeVisionController.Consume(body, run.Target.Size.x, run.Target.Size.y);
            if (grant == null || grant.Epoch != run.Anchor.Epoch ||
                !run.Driver.TryOffer(Observation(grant, point, body)))
                return BridgeResponse.Failure("vision_frame_stale", "帧已过期、已使用、乱序或来自其它视口");
            return Snapshot(run);
        }

        private static object Begin(JsonValue body, string stream, IBridgeServiceResolver services, long now)
        {
            if (cleanupFault)
                return BridgeResponse.Failure("pointer_release_failed", "上次未确认设备清理；重启 Unity Editor 前不得重新开始");
            if (active != null || GameViewGestureRunner.HasTimedGesture || InteractionGestureRunner.IsActive)
                return BridgeResponse.Failure("interaction_busy", "当前 Editor 已有输入执行者");
            string name = body.GetString("backend");
            var backend = services.GetAll<IGameViewPointerBackend>().OfType<IRealtimeGameViewPointerBackend>()
                .FirstOrDefault(b => b.Name == name);
            if (backend == null || !backend.SupportsDynamicDelivery)
                return BridgeResponse.Failure("pointer_backend_unavailable", "连续手势需要支持动态更新的玩家输入后端");
            if (!GameViewGestureRunner.TryTarget(out var target, out string reason))
                return BridgeResponse.Failure(reason, GameViewGestureRunner.RejectionMessage(reason));
            if (!TryPosition(body, target.Size, out var point))
                return BridgeResponse.Failure("invalid_argument", "x 和 y 必须是 Game View 左上原点的归一化坐标（0–1）");
            var grant = RealtimeVisionController.Consume(body, target.Size.x, target.Size.y);
            if (grant == null)
                return BridgeResponse.Failure("vision_frame_stale", "帧已过期、已使用、乱序或来自其它视口");
            var loop = PlayerLoop.GetCurrentPlayerLoop();
            if (!InstallInputHook(ref loop))
                return BridgeResponse.Failure("vision_input_hook_unavailable", "找不到唯一的玩家输入阶段；不会改为编辑器事件注入");
            PlayerLoop.SetPlayerLoop(loop);

            active = new Run
            {
                Id = Guid.NewGuid().ToString("N"), Stream = stream, Target = target, Backend = backend,
                Scene = SceneManager.GetActiveScene().handle, Anchor = grant,
                Driver = new RealtimeGestureDriver(backend, Stopwatch.Frequency, now, Time.frameCount, Observation(grant, point, body))
            };
            GameViewGestureReference.Current.Invalidate();
            EditorApplication.update += CheckEditor;
            EditorApplication.quitting += OnQuit;
            AssemblyReloadEvents.beforeAssemblyReload += OnReload;
            EditorApplication.QueuePlayerLoopUpdate();
            return Snapshot(active);
        }

        private static RealtimeGestureDriver.Observation Observation(RealtimeVisionController.FrameGrant grant, Vector2 point,
            JsonValue body) => new RealtimeGestureDriver.Observation(grant.Id, grant.CapturedTick, point,
                body.TryGetDouble("matcherScore", out double score) && score >= 0 && score <= 1 ? score : (double?)null);

        internal static bool TryPosition(JsonValue body, Vector2Int size, out Vector2 playerPoint)
        {
            playerPoint = default;
            if (!body.TryGetDouble("x", out double x) || !(x >= 0 && x <= 1) ||
                !body.TryGetDouble("y", out double y) || !(y >= 0 && y <= 1))
                return false;
            playerPoint = new Vector2((float)(x * (size.x - 1)), (float)((1 - y) * (size.y - 1)));
            return true;
        }

        private static void CheckEditor()
        {
            long now = Stopwatch.GetTimestamp();
            if (!Maintain(now) || now < active.NextPolicyCheck) return;
            active.NextPolicyCheck = now + Stopwatch.Frequency / 20;
            if (!RealtimeVisionController.OwnsStream(active.Stream)) End("vision_not_allowed");
        }

        private static void DispatchBeforePlayerInput()
        {
            long now = Stopwatch.GetTimestamp();
            if (!Maintain(now)) return;
            if (active.Driver.HasPending && !RealtimeVisionController.OwnsStream(active.Stream))
            {
                End("vision_not_allowed");
                return;
            }
            active.Driver.Step(Stopwatch.GetTimestamp(), Time.frameCount, RealtimeVisionController.IsFreshForGesture);
            if (active.Driver.Finished) Detach();
        }

        private static bool Maintain(long now)
        {
            if (active == null) return false;
            try
            {
                if (!GameViewGestureRunner.TryTarget(out var target, out string reason))
                    End(reason);
                else if (!active.Backend.SupportsDynamicDelivery)
                    End("pointer_backend_unavailable");
                else if (!active.Target.Matches(target) || active.Scene != SceneManager.GetActiveScene().handle ||
                    !RealtimeVisionController.MatchesLiveControlFrame(active.Anchor, target))
                    End("gesture_context_changed");
                else if (!active.Driver.CheckHealth(now))
                    Detach();
            }
            catch (Exception) { End("pointer_backend_error"); }
            return active != null;
        }

        internal static void StreamClosed(string stream)
        {
            if (active?.Stream == stream) End("vision_stream_closed");
            if (terminal?.Stream == stream) terminal = null;
        }

        private static void OnQuit() => End("gesture_bridge_stopped");
        private static void OnReload() => End("gesture_interrupted_by_reload");

        private static void End(string code)
        {
            if (active == null) return;
            active.Driver.Finish(code);
            Detach();
        }

        private static void Detach()
        {
            if (!active.Driver.DeviceRemoved) cleanupFault = true;
            terminal = active;
            active = null;
            EditorApplication.update -= CheckEditor;
            EditorApplication.quitting -= OnQuit;
            AssemblyReloadEvents.beforeAssemblyReload -= OnReload;
            var loop = PlayerLoop.GetCurrentPlayerLoop();
            if (RemoveInputHook(ref loop)) PlayerLoop.SetPlayerLoop(loop);
        }

        internal static bool InstallInputHook(ref PlayerLoopSystem root) =>
            Count(root, InputPhase) == 1 && Count(root, typeof(InputMarker)) == 0 && Rewrite(ref root, true);

        internal static bool RemoveInputHook(ref PlayerLoopSystem root) => Rewrite(ref root, false);

        private static int Count(PlayerLoopSystem node, Type type)
        {
            int count = node.type == type ? 1 : 0;
            if (node.subSystemList != null)
                foreach (var child in node.subSystemList) count += Count(child, type);
            return count;
        }

        private static bool Rewrite(ref PlayerLoopSystem node, bool insert)
        {
            if (node.subSystemList == null) return false;
            bool changed = false;
            var children = new List<PlayerLoopSystem>(node.subSystemList.Length + 1);
            foreach (var entry in node.subSystemList)
            {
                if (!insert && entry.type == typeof(InputMarker))
                {
                    changed = true;
                    continue;
                }
                if (insert && entry.type == InputPhase)
                {
                    children.Add(new PlayerLoopSystem { type = typeof(InputMarker), updateDelegate = DispatchBeforePlayerInput });
                    changed = true;
                }
                var child = entry;
                if (Rewrite(ref child, insert)) changed = true;
                children.Add(child);
            }
            if (changed) node.subSystemList = children.ToArray();
            return changed;
        }

        private static JsonValue Snapshot(Run run)
        {
            var driver = run.Driver;
            var result = JsonValue.NewObject();
            result["ok"] = true;
            result["controlId"] = run.Id;
            result["state"] = driver.Finished ? "ended" : driver.Releasing ? "releasing" : "active";
            result["reason"] = driver.Error == null ? JsonValue.Null : JsonValue.FromString(driver.Error);
            result["lastAcceptedFrameId"] = driver.LastAcceptedFrame;
            result["lastQueuedFrameId"] = driver.LastQueuedFrame;
            result["lastQueuedTick"] = driver.LastQueuedTick;
            result["queued"] = driver.Queued;
            result["superseded"] = driver.Superseded;
            result["expired"] = driver.Expired;
            result["releaseQueued"] = driver.ReleaseQueued;
            result["deviceRemoved"] = driver.DeviceRemoved;
            return result;
        }

        internal static void DescribePreviewDispatch(string stream, GameViewFrameSampler.Frame frame,
            IDictionary<string, string> headers)
        {
            var run = active ?? terminal;
            if (run == null || run.Stream != stream || run.Anchor.Epoch != frame.Epoch) return;
            var driver = run.Driver;
            headers["X-Vision-Control-State"] = driver.Finished ? "ended" : driver.Releasing ? "releasing" : "active";
            if (driver.Error != null) headers["X-Vision-Control-Reason"] = driver.Error;
            if (driver.LastQueuedObservation is not RealtimeGestureDriver.Observation action) return;
            headers["X-Vision-Action"] = driver.Queued == 1 ? "begin" : "update";
            headers["X-Vision-Action-Frame"] = action.FrameId.ToString(CultureInfo.InvariantCulture);
            headers["X-Vision-Action-Epoch"] = run.Anchor.Epoch.ToString(CultureInfo.InvariantCulture);
            var size = run.Target.Size;
            headers["X-Vision-Action-X"] = (action.Position.x / Mathf.Max(size.x - 1, 1)).ToString("R", CultureInfo.InvariantCulture);
            headers["X-Vision-Action-Y"] = (1f - action.Position.y / Mathf.Max(size.y - 1, 1)).ToString("R", CultureInfo.InvariantCulture);
            if (action.Score.HasValue)
                headers["X-Vision-Score"] = action.Score.Value.ToString("R", CultureInfo.InvariantCulture);
        }
    }
}
