using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Threading;
using Unity.Collections;
using UnityEditor;
using UnityEngine;
using UnityEngine.LowLevel;
using UnityEngine.PlayerLoop;
using UnityEngine.Rendering;
using UnityEngine.SceneManagement;

namespace Mk.UnityAgentBridge.Editor.Capture
{
    // A single producer for the main Game View. Never capture from EditorApplication.update:
    // the player/render loop may have stopped while Editor callbacks are still running.
    internal static class GameViewFrameSampler
    {
        private const int SlotCount = 2;
        private const int MaxPublicationAgeMs = 250;
        private sealed class RenderMarker { }
        private sealed class Slot
        {
            internal RenderTexture Texture;
            internal AsyncGPUReadbackRequest Request;
        }

        internal sealed class Frame
        {
            internal readonly long Id, Epoch, CapturedTick, PublishedTick;
            internal readonly int PlayerFrame, Width, Height, ReferenceWidth, ReferenceHeight;
            internal readonly byte[] Rgba;

            internal Frame(long id, long epoch, int playerFrame, long capturedTick, long publishedTick,
                int width, int height, Vector2Int reference, byte[] rgba)
            {
                Id = id;
                Epoch = epoch;
                PlayerFrame = playerFrame;
                CapturedTick = capturedTick;
                PublishedTick = publishedTick;
                Width = width;
                Height = height;
                ReferenceWidth = reference.x;
                ReferenceHeight = reference.y;
                Rgba = rgba;
            }
        }

        private static readonly Slot[] Slots = new Slot[SlotCount] { new Slot(), new Slot() };
        private static Frame latest;
        private static bool running, hasTarget;
        private static GameViewSurface.GestureTarget current;
        private static int longEdge, lastPlayerFrame, lastRenderedFrame;
        private static long epoch, sequence, interval, nextCapture, lastRenderBoundary;
        internal static int Pending { get; private set; }
        internal static int Dropped { get; private set; }
        internal static int ReadbackErrors { get; private set; }
        internal static long CpuSampleTicks { get; private set; }
        internal static int Submitted { get; private set; }

        static GameViewFrameSampler()
        {
            EditorApplication.playModeStateChanged += change =>
            {
                if (change == PlayModeStateChange.ExitingPlayMode || change == PlayModeStateChange.EnteredEditMode)
                    Stop();
            };
            EditorApplication.pauseStateChanged += _ => Invalidate();
            AssemblyReloadEvents.beforeAssemblyReload += Shutdown;
            EditorApplication.quitting += Shutdown;
            SceneManager.activeSceneChanged += (_, __) => Invalidate();
            SceneManager.sceneLoaded += (_, __) => Invalidate();
            SceneManager.sceneUnloaded += _ => Invalidate();
        }

        // Thread-safe immutable publication, shared by local consumers. No Unity API from a network thread.
        internal static Frame Latest
        {
            get
            {
                var frame = Volatile.Read(ref latest);
                return frame != null && IsFresh(frame.CapturedTick, Stopwatch.GetTimestamp())
                    ? frame : null;
            }
        }

        internal static Frame LatestForCurrentContext()
        {
            CheckContext();
            return Latest;
        }

        internal static bool IsCurrentEpoch(long candidate)
        {
            CheckContext();
            return running && hasTarget && candidate == epoch;
        }

        // A caller which already re-sampled the current focused surface does not need a second reflection lookup.
        internal static bool MatchesSampledTarget(long candidate, GameViewSurface.GestureTarget target) =>
            running && hasTarget && candidate == epoch && current.Matches(target);

        internal static double AgeMs(long from, long to) => (to - from) * 1000.0 / Stopwatch.Frequency;

        internal static bool IsFresh(long captured, long now) =>
            captured > 0 && now >= captured && AgeMs(captured, now) <= MaxPublicationAgeMs;

        internal static bool CanPublish(long generation, long candidateGeneration, long lastId, long candidateId,
            long captured, long now) =>
            generation == candidateGeneration && candidateId > lastId && IsFresh(captured, now);

        internal static string Start(int requestedLongEdge, int framesPerSecond)
        {
            if (running) return "stream_busy";
            if (!EditorApplication.isPlaying || Application.isBatchMode) return "capture_unavailable";
            if (!SystemInfo.supportsAsyncGPUReadback) return "async_readback_unavailable";
            if (requestedLongEdge < 64 || requestedLongEdge > 640 || framesPerSecond < 1 || framesPerSecond > 30)
                return "invalid_argument";
            var loop = PlayerLoop.GetCurrentPlayerLoop();
            if (!InstallRenderHook(ref loop)) return "render_hook_unavailable";
            PlayerLoop.SetPlayerLoop(loop);
            longEdge = requestedLongEdge;
            interval = Stopwatch.Frequency / framesPerSecond;
            Dropped = ReadbackErrors = Submitted = 0;
            CpuSampleTicks = 0;
            Invalidate();
            running = true;
            EditorApplication.update += CheckContext;
            return null;
        }

        internal static void Stop()
        {
            if (!running) return;
            running = false;
            Invalidate();
            EditorApplication.update -= CheckContext;
            var loop = PlayerLoop.GetCurrentPlayerLoop();
            if (RemoveRenderHook(ref loop)) PlayerLoop.SetPlayerLoop(loop);
        }

        internal static bool InstallRenderHook(ref PlayerLoopSystem loop)
        {
            if (CountType(loop, typeof(PostLateUpdate.TriggerEndOfFrameCallbacks)) != 1
                || CountType(loop, typeof(RenderMarker)) != 0)
                return false;
            return EditLoop(ref loop, install: true);
        }

        internal static bool RemoveRenderHook(ref PlayerLoopSystem loop) => EditLoop(ref loop, install: false);

        private static int CountType(PlayerLoopSystem node, Type type)
        {
            var count = node.type == type ? 1 : 0;
            if (node.subSystemList != null)
                foreach (var child in node.subSystemList)
                    count += CountType(child, type);
            return count;
        }

        private static bool EditLoop(ref PlayerLoopSystem node, bool install)
        {
            var input = node.subSystemList;
            if (input == null) return false;
            var children = new List<PlayerLoopSystem>(input.Length + 1);
            bool changed = false;
            foreach (var original in input)
            {
                var child = original;
                if (!install && child.type == typeof(RenderMarker))
                {
                    changed = true;
                    continue;
                }

                if (EditLoop(ref child, install)) changed = true;
                children.Add(child);
                if (install && child.type == typeof(PostLateUpdate.TriggerEndOfFrameCallbacks))
                {
                    children.Add(new PlayerLoopSystem { type = typeof(RenderMarker), updateDelegate = Sample });
                    changed = true;
                }
            }
            if (changed) node.subSystemList = children.ToArray();
            return changed;
        }

        private static void Invalidate()
        {
            epoch++;
            hasTarget = false;
            nextCapture = 0;
            lastPlayerFrame = lastRenderedFrame = -1;
            lastRenderBoundary = 0;
            Volatile.Write(ref latest, null);
        }

        private static bool TryContext(out RenderTexture surface, out GameViewSurface.GestureTarget target)
        {
            surface = null;
            target = default;
            if (!running || !EditorApplication.isPlaying || EditorApplication.isPaused ||
                EditorApplication.isCompiling || EditorApplication.isUpdating)
                return false;
            if (!GameViewSurface.TrySampleFocused(out var focused, out _)) return false;
            surface = GameViewSurface.Find(out var view);
            return GameViewSurface.TryCaptureTarget(view, surface, out target) && focused.Matches(target);
        }

        private static void CheckContext()
        {
            if (!hasTarget) return;
            if (!TryContext(out _, out var observed) || !current.Matches(observed))
                Invalidate();
        }

        private static void Sample()
        {
            long now = Stopwatch.GetTimestamp();
            int observedPlayerFrame = Time.frameCount, observedRenderFrame = Time.renderedFrameCount;
            if (observedPlayerFrame == lastPlayerFrame || observedRenderFrame == lastRenderedFrame) return;
            if (!TryContext(out var surface, out var target))
            {
                if (hasTarget) Invalidate();
                return;
            }
            if (!hasTarget || !current.Matches(target))
            {
                Invalidate();
                current = target;
                hasTarget = true;
            }
            // At this hook the 2022.3 Editor's main Game View surface can still show the
            // previous player frame. Give it the earlier boundary's timestamp, never the
            // request/callback time. After any invalidation wait through a full new boundary.
            int playerFrame = lastPlayerFrame;
            long captured = lastRenderBoundary;
            lastPlayerFrame = observedPlayerFrame;
            lastRenderedFrame = observedRenderFrame;
            lastRenderBoundary = now;
            if (captured == 0 || observedPlayerFrame != playerFrame + 1 ||
                now < nextCapture || !IsFresh(captured, now)) return;
            if (nextCapture == 0 || now - nextCapture > interval) nextCapture = now;
            nextCapture += interval;
            Slot slot = null;
            foreach (var candidate in Slots)
                if (candidate.Texture == null)
                {
                    slot = candidate;
                    break;
                }
            if (slot == null)
            {
                Dropped++;
                return;
            }

            var id = ++sequence;
            var originEpoch = epoch;
            var scale = Mathf.Min(1f, longEdge / (float)Mathf.Max(surface.width, surface.height));
            var width = Mathf.Max(1, Mathf.RoundToInt(surface.width * scale));
            var height = Mathf.Max(1, Mathf.RoundToInt(surface.height * scale));
            var topOrigin = SystemInfo.graphicsUVStartsAtTop;
            var previous = RenderTexture.active;
            try
            {
                slot.Texture = RenderTexture.GetTemporary(width, height, 0, RenderTextureFormat.ARGB32);
                Pending++;
                Graphics.Blit(surface, slot.Texture);
                slot.Request = AsyncGPUReadback.Request(slot.Texture, 0, TextureFormat.RGBA32,
                    request => FinishReadback(slot, request, id, originEpoch, playerFrame, captured, width, height, target, topOrigin));
                Submitted++;
            }
            catch (Exception)
            {
                Release(slot);
                ReadbackErrors++;
            }
            finally
            {
                RenderTexture.active = previous;
                CpuSampleTicks += Stopwatch.GetTimestamp() - now;
            }
        }

        private static void FinishReadback(Slot slot, AsyncGPUReadbackRequest request, long id, long originEpoch,
            int playerFrame, long sampled, int width, int height, GameViewSurface.GestureTarget target, bool topOrigin)
        {
            try
            {
                var completed = Stopwatch.GetTimestamp();
                if (!running || !CanPublish(epoch, originEpoch, latest?.Id ?? 0, id, sampled, completed)) return;
                if (!TryContext(out _, out var observed) || !target.Matches(observed))
                {
                    Invalidate();
                    return;
                }
                if (request.hasError)
                {
                    ReadbackErrors++;
                    return;
                }
                var source = request.GetData<byte>();
                if (source.Length != width * height * 4)
                {
                    ReadbackErrors++;
                    return;
                }

                var rgba = CopyTopLeftRgba(source, width, height, topOrigin);
                Volatile.Write(ref latest, new Frame(id, originEpoch, playerFrame, sampled, Stopwatch.GetTimestamp(),
                    width, height, target.Size, rgba));
            }
            catch (Exception)
            {
                ReadbackErrors++;
            }
            finally
            {
                Release(slot);
            }
        }

        // Match the existing Game View PNG coordinate convention: row zero is the image top.
        internal static byte[] CopyTopLeftRgba(NativeArray<byte> source, int width, int height, bool topOrigin)
        {
            var rgba = new byte[source.Length];
            if (topOrigin)
            {
                source.CopyTo(rgba);
                return rgba;
            }

            int stride = width * 4;
            for (int y = 0; y < height; y++)
                NativeArray<byte>.Copy(source, (height - 1 - y) * stride, rgba, y * stride, stride);
            return rgba;
        }

        private static void Release(Slot slot)
        {
            if (slot.Texture == null) return;
            RenderTexture.ReleaseTemporary(slot.Texture);
            slot.Texture = null;
            Pending--;
        }

        private static void Shutdown()
        {
            Stop();
            foreach (var slot in Slots)
            {
                if (slot.Texture == null) continue;
                // Reload/quit only. Normal stop never waits on the GPU.
                slot.Request.WaitForCompletion();
                Release(slot);
            }
        }
    }
}
