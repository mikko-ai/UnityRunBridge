using System;
using System.IO;
using System.Linq;
using Mk.UnityAgentBridge.Editor.Contracts;
using Mk.UnityAgentBridge.Editor.Capture;
using Mk.UnityAgentBridge.Editor.Jobs;
using Mk.UnityAgentBridge.Editor.Json;
using Mk.UnityAgentBridge.Editor.Routing;
using UnityEditor;
using UnityEngine;
using UnityEngine.SceneManagement;

namespace Mk.UnityAgentBridge.Editor.Interaction
{
    internal static class GameViewGestureRunner
    {
        private const string JobKind = "game-view-gesture";
        private const double StallSeconds = 0.5;
        private static Run active;
        // Other interaction routes share this ownership check with continuous control.
        internal static bool IsActive => active != null || RealtimeGestureController.IsActive;
        internal static bool HasTimedGesture => active != null;

        private sealed class Run
        {
            internal JobHandle Job;
            internal GameViewTrajectory Path;
            internal GameViewSurface.GestureTarget Target;
            internal IGameViewPointerBackend Backend;
            internal IGameViewPointerDevice Device;
            internal RealtimeVisionController.FrameGrant Vision;
            internal string AuditPath, SessionId;
            internal int SceneHandle, Frame, Samples, LastAtMs, ReleaseFrame;
            internal double LastAdvance, BeganAt;
            internal int LastRecordedMs = -100;
            internal bool Pressed, UpQueued, AuditStarted;
            internal Vector2 Last;
            internal readonly JsonValue Trace = JsonValue.NewArray();
        }

        internal static object Status(IBridgeServiceResolver services)
        {
            var result = JsonValue.NewObject();
            var backends = JsonValue.NewArray();
            var continuous = JsonValue.NewArray();
            foreach (var backend in services.GetAll<IGameViewPointerBackend>())
            {
                backends.Add(JsonValue.FromString(backend.Name));
                if (backend is IRealtimeGameViewPointerBackend realtime && realtime.SupportsDynamicDelivery)
                    continuous.Add(JsonValue.FromString(backend.Name));
            }
            result["ok"] = true;
            result["backends"] = backends;
            result["continuousBackends"] = continuous;
            result["busy"] = IsActive || InteractionGestureRunner.IsActive;
            result["activeJobId"] = active != null ? JsonValue.FromString(active.Job.JobId) : JsonValue.Null;
            bool ready = TryTarget(out var target, out string code);
            result["ready"] = ready;
            if (ready)
            {
                result["referenceWidth"] = target.Size.x;
                result["referenceHeight"] = target.Size.y;
            }
            else
            {
                result["reason"] = code;
                result["message"] = RejectionMessage(code);
            }
            return result;
        }

        internal static object Start(BridgeRequestContext ctx, IBridgeServiceResolver services) =>
            Start(ctx, services, fromVision: false);

        internal static object Focus(BridgeRequestContext ctx)
        {
            if (ctx.Body?.GetBoolean("confirm") != true)
                return BridgeResponse.Failure("game_view_focus_confirmation_required", "聚焦前需要显式确认。");
            try
            {
                if (!BridgeProjectConfig.Load().GameViewFocusAllowed)
                    return BridgeResponse.Failure("game_view_focus_not_allowed", "项目未授权聚焦主 Game 标签。");
            }
            catch (Exception)
            {
                return BridgeResponse.Failure("game_view_focus_not_allowed", "无法读取项目聚焦授权。");
            }
            if (IsActive || InteractionGestureRunner.IsActive)
                return BridgeResponse.Failure("interaction_busy", "已有输入任务；不会在任务运行中切换标签。");
            if (!TryStablePlayMode(out string reason) || !GameViewSurface.TryFocusExistingMain(out reason))
                return BridgeResponse.Failure(reason, RejectionMessage(reason));

            GameViewGestureReference.Current.Invalidate();
            bool ready = TryTarget(out _, out reason);
            var result = JsonValue.NewObject();
            result["ok"] = true;
            result["code"] = "game_view_focus_requested";
            result["ready"] = ready;
            if (!ready) result["reason"] = reason;
            return result;
        }

        internal static object StartFromVision(BridgeRequestContext ctx, IBridgeServiceResolver services) =>
            Start(ctx, services, fromVision: true);

        private static object Start(BridgeRequestContext ctx, IBridgeServiceResolver services, bool fromVision)
        {
            var body = ctx.Body;
            if (body == null || !body.TryGetString("backend", out string name)
                || !GameViewTrajectory.TryRead(body, out var path))
                return BridgeResponse.Failure("invalid_argument", "需要指定手势后端、参考尺寸和合法的跨帧轨迹");
            var backend = services.GetAll<IGameViewPointerBackend>().FirstOrDefault(b => b.Name == name);
            if (backend == null)
                return BridgeResponse.Failure("pointer_backend_unavailable", "当前工程不支持请求的玩家输入后端");
            if (IsActive || InteractionGestureRunner.IsActive)
                return BridgeResponse.Failure("interaction_busy", "当前 Editor 已有输入执行者");
            if (!TryTarget(out var target, out string blocked))
                return BridgeResponse.Failure(blocked, RejectionMessage(blocked));
            if (target.Size != path.Size)
                return BridgeResponse.Failure("game_view_resized", "Game View 与参考尺寸不同；请重新截图并生成轨迹");

            string session = SessionService.CurrentSessionId;
            int scene = SceneManager.GetActiveScene().handle;
            RealtimeVisionController.FrameGrant vision = null;
            if (fromVision)
            {
                vision = RealtimeVisionController.Consume(body, target.Size.x, target.Size.y);
                if (vision == null)
                    return BridgeResponse.Failure("vision_frame_stale", "帧引用已失效、已使用或不属于当前视口");
            }
            else
            {
                if (!body.TryGetString("frameToken", out var frameToken) || string.IsNullOrWhiteSpace(frameToken))
                    return BridgeResponse.Failure("gesture_frame_required", "先运行 snapshot，再用这张图和它的凭据执行手势");
                if (!GameViewGestureReference.Current.Matches(frameToken, target, session, scene))
                    return BridgeResponse.Failure("gesture_frame_stale", "截图已失效：场景、Game View 或会话已改变，或截图已用过。请重新截图并核对轨迹");
            }

            string auditPath = null;
            try { auditPath = System.IO.Path.Combine(ArtifactPathGuard.ResolveArtifactDirectory(), "game-view-gestures.jsonl"); }
            catch (Exception) { }  // Observability cannot change whether player input ran.
            var run = new Run
            {
                Path = path, Target = target, Backend = backend, AuditPath = auditPath, Vision = vision,
                SessionId = session, SceneHandle = scene,
                Frame = Time.frameCount, LastAdvance = EditorApplication.timeSinceStartup
            };
            var result = JobManager.StartJob(JobKind, handle =>
            {
                GameViewGestureReference.Current.Invalidate();
                run.Job = handle;
                active = run;
                EditorApplication.update += Tick;
                AssemblyReloadEvents.beforeAssemblyReload += OnReload;
                EditorApplication.quitting += OnQuit;
                run.AuditStarted = WriteAudit(run, "accepted", null, null);
                EditorApplication.QueuePlayerLoopUpdate();
            }, path.DurationMs / 1000.0 + 3.0, onInterrupt: OnJobInterrupt);
            if (!result.Ok)
                return BridgeResponse.Failure(result.ErrorCode, result.ErrorMessage);
            var accepted = JsonValue.NewObject();
            accepted["ok"] = true;
            accepted["jobId"] = result.JobId;
            return accepted;
        }

        internal static object Cancel(BridgeRequestContext ctx)
        {
            string id = ctx.Body?.GetString("jobId");
            if (active == null || active.Job.JobId != id)
                return BridgeResponse.Failure("pointer_job_not_running", "该运行 ID 未占用 Game View 指针");
            return Finish("gesture_cancelled", "调用方取消了手势")
                ? BridgeResponse.Success("cancelled", "手势已结束，虚拟指针已释放")
                : BridgeResponse.Failure("pointer_release_failed", "未能确认指针释放");
        }

        internal static void Stop() => Finish("gesture_bridge_stopped", "Bridge 关闭，手势已结束");
        private static void OnReload() => Finish("gesture_interrupted_by_reload", "脚本重载中断手势");
        private static void OnQuit() => Stop();

        private static void OnJobInterrupt(string reason)
        {
            if (reason == "play_mode_exited")
                Finish("gesture_play_mode_ended", "Play Mode 已结束");
            else
                Finish(reason, "手势任务超时，已停止；核对释放证据和当前画面，不要自动重放。");
        }

        internal static bool TryTarget(out GameViewSurface.GestureTarget target, out string code)
        {
            target = default;
            return TryStablePlayMode(out code) && GameViewSurface.TrySampleFocused(out target, out code);
        }

        private static bool TryStablePlayMode(out string code)
        {
            code = "not_in_play_mode";
            if (!EditorApplication.isPlaying || !EditorApplication.isPlayingOrWillChangePlaymode)
                return false;
            code = "game_view_paused";
            if (EditorApplication.isPaused)
                return false;
            code = "game_view_editor_busy";
            if (EditorApplication.isCompiling || EditorApplication.isUpdating)
                return false;
            code = null;
            return true;
        }

        internal static string RejectionMessage(string code) => code switch
        {
            "not_in_play_mode" => "先进入 Play Mode，等待游戏画面出现后重新截图。",
            "game_view_paused" => "先取消 Unity 暂停，再重新截图。",
            "game_view_editor_busy" => "先等 Unity 完成编译或资源刷新，再重新截图。",
            "game_view_application_background" => "把这个 Unity 编辑器窗口切到桌面前台，再选中它的 Game 标签并重新截图。",
            "game_view_not_focused" => "Unity 已在前台，请选中 Game 标签并重新截图。",
            "game_view_not_primary" => "请切回主 Game View 后重新截图，不要使用另一个 Game View 或设备模拟器。",
            "game_view_unavailable" => "Game View 尚无可读画面，等画面显示后重新截图。",
            "game_view_display_unsupported" => "绝对坐标手势只支持 Game View 的 Display 1；请切回该显示器后重新截图。",
            "game_view_pointer_locked" => "游戏锁定了指针；绝对坐标手势不可用，请先在游戏中解除锁定。",
            _ => "Game View 不可用；请检查当前窗口和 Play Mode 状态。",
        };

        private static void Tick()
        {
            var run = active;
            try
            {
                if (JobManager.GetJob(run.Job.JobId)?.Status != JobStatus.Running)
                {
                    Finish("gesture_job_ended", "任务已停止");
                    return;
                }
                if (!TryTarget(out var current, out string blocked))
                {
                    Finish(blocked, RejectionMessage(blocked));
                    return;
                }
                if (!run.Target.Matches(current) || run.SessionId != SessionService.CurrentSessionId
                    || run.SceneHandle != SceneManager.GetActiveScene().handle)
                {
                    Finish("gesture_context_changed", "视口、场景或运行会话已改变");
                    return;
                }
                if (run.Device != null && !run.Device.IsCurrent)
                {
                    Finish("pointer_device_changed", "当前指针输入设备已改变");
                    return;
                }
                double now = EditorApplication.timeSinceStartup;
                if (now - run.LastAdvance > StallSeconds)
                {
                    Finish("gesture_frame_stalled", "玩家帧停顿；未跳过尚未执行的轨迹");
                    return;
                }
                int frame = Time.frameCount;
                if (frame <= run.Frame)
                    return;
                run.Frame = frame;
                run.LastAdvance = now;
                if (run.UpQueued)
                {
                    // Wait past the player update that consumes the up event before removing the device.
                    if (frame >= run.ReleaseFrame + 2)
                        Finish(null, null);
                    return;
                }
                if (run.Vision != null && !RealtimeVisionController.CanDispatch(run.Vision, run.Device == null))
                {
                    Finish("vision_frame_stale", "派发时视口、帧龄或实时帧会话已失效");
                    return;
                }
                if (run.Device == null)
                {
                    run.Device = run.Backend.Open();
                    run.BeganAt = now;
                    run.Pressed = true;
                    Send(run, run.Path.Sample(0), 0, true);
                    return;
                }
                double elapsed = (now - run.BeganAt) * 1000;
                if (elapsed < run.Path.DurationMs)
                    Send(run, run.Path.Sample(elapsed), (int)elapsed, true);
                else if (run.Last != run.Path.Sample(run.Path.DurationMs))
                    Send(run, run.Path.Sample(run.Path.DurationMs), run.Path.DurationMs, true);
                else
                {
                    run.Device.Send(run.Path.ToPlayer(run.Last), false);
                    run.UpQueued = true;
                    run.ReleaseFrame = frame;
                    EditorApplication.QueuePlayerLoopUpdate();
                }
            }
            catch (Exception)
            {
                Finish("pointer_backend_error", "玩家输入后端执行异常；已尝试释放，不会重试");
            }
        }

        private static void Send(Run run, Vector2 point, int at, bool pressed)
        {
            run.Device.Send(run.Path.ToPlayer(point), pressed);
            run.Last = point;
            run.LastAtMs = at;
            run.Samples++;
            if (at - run.LastRecordedMs >= 100 || at == run.Path.DurationMs)
                RecordLastPoint(run);
            EditorApplication.QueuePlayerLoopUpdate();
        }

        private static void RecordLastPoint(Run run)
        {
            var sample = JsonValue.NewObject();
            sample["atMs"] = run.LastAtMs;
            sample["x"] = run.Last.x;
            sample["y"] = run.Last.y;
            run.Trace.Add(sample);
            run.LastRecordedMs = run.LastAtMs;
        }

        private static bool Finish(string code, string message)
        {
            var run = active;
            if (run == null) return true;
            EditorApplication.update -= Tick;
            AssemblyReloadEvents.beforeAssemblyReload -= OnReload;
            EditorApplication.quitting -= OnQuit;
            bool released = true;
            if (run.Device != null)
            {
                if (run.Pressed && !run.UpQueued)
                {
                    try { run.Device.Send(run.Path.ToPlayer(run.Last), false); }
                    catch (Exception) { }  // Still remove the virtual device even when a release cannot be queued.
                }
                try { run.Device.Dispose(); }
                catch (Exception) { released = false; }
            }
            active = null;
            if (!released)
            {
                code = "pointer_release_failed";
                message = "未能确认虚拟指针释放，停止执行";
            }
            var status = JsonValue.NewObject();
            status["backend"] = run.Backend.Name;
            status["referenceWidth"] = run.Path.Size.x;
            status["referenceHeight"] = run.Path.Size.y;
            status["samples"] = run.Samples;
            if (run.Samples > 0 && run.LastAtMs != run.LastRecordedMs)
                RecordLastPoint(run);
            status["trajectory"] = run.Trace;
            status["inputDispatched"] = run.Samples > 0;
            status["releaseQueued"] = run.UpQueued;
            status["released"] = released;
            status["auditAvailable"] = WriteAudit(run, code == null ? "finished" : "stopped", code, status)
                && run.AuditStarted;
            if (code == null) run.Job.Succeed(status);
            else run.Job.Fail(code, message, status);
            return released;
        }

        private static bool WriteAudit(Run run, string phase, string error, JsonValue evidence)
        {
            if (run.AuditPath == null) return false;
            var line = JsonValue.NewObject();
            line["time"] = DateTime.UtcNow.ToString("O");
            line["jobId"] = run.Job.JobId;
            line["backend"] = run.Backend.Name;
            line["phase"] = phase;
            line["code"] = error == null ? JsonValue.Null : JsonValue.FromString(error);
            line["plannedDurationMs"] = run.Path.DurationMs;
            line["result"] = evidence ?? JsonValue.Null;
            try
            {
                File.AppendAllText(run.AuditPath, line + "\n");
                return true;
            }
            catch (Exception) { return false; }
        }
    }
}
