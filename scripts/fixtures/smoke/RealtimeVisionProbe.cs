using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using UnityEditor;
using UnityEngine;
using UnityEngine.SceneManagement;

[InitializeOnLoad]
public static class RealtimeVisionProbe
{
    private const string Trigger = "render-sampling.request";
    private const string Report = "render-sampling.json";
    private const BindingFlags Internal = BindingFlags.NonPublic | BindingFlags.Static;
    private static readonly Type Sampler = Type.GetType(
        "Mk.UnityAgentBridge.Editor.Capture.GameViewFrameSampler, Mk.UnityAgentBridge.Editor.Features");
    private static Stats stats;
    private static long last, stopAt;
    private static long playerUpdate, nextMemory;
    private static string trial;
    private static int guardPhase;
    private static long epochBeforeFault, resumeAt;
    private static EditorWindow originalGame, otherWindow;

    public sealed class OtherWindow : EditorWindow { }

    [Serializable]
    private sealed class Stats
    {
        public string error;
        public double elapsedSeconds, cpuSampleMs;
        public int submitted, pending, dropped, errors, focusMisses;
        public long firstTicks, lastTicks, clockHz = Stopwatch.Frequency;
        public long peakManagedBytes, peakUnityAllocatedBytes;
        public List<float> playerFrameMs = new List<float>();
        public List<Sample> samples = new List<Sample>();
        public bool sameSizeSceneInvalidated, sceneRecovered, focusInvalidated, focusRecovered;
        public bool pauseInvalidated, pauseRecovered, stallExpired, stallRecovered;
        public bool stoppedFrameCleared;
    }

    [Serializable]
    private struct Sample
    {
        public long id, epoch, captured, published;
        public int rendered, playerFrame, layoutWidth, layoutHeight;
        public bool orientation;
    }

    static RealtimeVisionProbe() => EditorApplication.update += Tick;

    private static void Tick()
    {
        if (stats == null)
        {
            if (!File.Exists(Trigger) || !EditorApplication.isPlaying) return;
            trial = File.ReadAllText(Trigger);
            File.Delete(Trigger);
            stats = new Stats();
            last = playerUpdate = 0;
            guardPhase = 0;
            stats.firstTicks = Stopwatch.GetTimestamp();
            stopAt = stats.firstTicks + (trial == "guards" ? 10 : 5) * Stopwatch.Frequency;
            nextMemory = stats.firstTicks;
            if (trial == "baseline" || trial == "passive") return;
            if (Sampler == null)
                stats.error = "sampler_missing";
            else
                stats.error = (string)Sampler.GetMethod("Start", Internal).Invoke(null, new object[] { 384, 20 });
            if (stats.error != null) Finish();
            return;
        }

        var now = Stopwatch.GetTimestamp();
        if (now >= nextMemory)
        {
            stats.peakManagedBytes = Math.Max(stats.peakManagedBytes, GC.GetTotalMemory(false));
            stats.peakUnityAllocatedBytes = Math.Max(stats.peakUnityAllocatedBytes,
                UnityEngine.Profiling.Profiler.GetTotalAllocatedMemoryLong());
            nextMemory = now + Stopwatch.Frequency / 2;
        }
        if (RealtimeVisionTarget.LastFrameTick != playerUpdate)
        {
            playerUpdate = RealtimeVisionTarget.LastFrameTick;
            if (RealtimeVisionTarget.LastFrameMs > 0) stats.playerFrameMs.Add(RealtimeVisionTarget.LastFrameMs);
        }
        if (!UnityEditorInternal.InternalEditorUtility.isApplicationActive ||
            EditorWindow.focusedWindow?.GetType().FullName != "UnityEditor.GameView")
            stats.focusMisses++;
        var frame = ReadLatest();
        if (trial == "guards")
        {
            GuardTick(frame);
            if (stats != null && Stopwatch.GetTimestamp() >= stopAt)
            {
                stats.error = "guard_timeout_stage_" + guardPhase;
                Finish();
            }
            return;
        }
        if (frame != null)
        {
            var type = frame.GetType();
            T Read<T>(string key) => (T)type.GetField(key, BindingFlags.Instance | BindingFlags.NonPublic).GetValue(frame);
            long id = Read<long>("Id");
            if (id > last)
            {
                last = id;
                var pixels = Read<byte[]>("Rgba");
                int w = Read<int>("Width"), h = Read<int>("Height");
                byte Channel(float x, float y, int offset) => pixels[4 * ((int)(y * h) * w + (int)(x * w)) + offset];
                int rendered = 0;
                for (int i = 0; i < 16; i++)
                    if (Channel(.105f + i * .036f, .062f, 0) > 200) rendered |= 1 << i;
                stats.samples.Add(new Sample {
                    id = last, epoch = Read<long>("Epoch"), captured = Read<long>("CapturedTick"),
                    published = Read<long>("PublishedTick"), rendered = rendered, playerFrame = Read<int>("PlayerFrame"),
                    layoutWidth = Read<int>("ReferenceWidth"), layoutHeight = Read<int>("ReferenceHeight"),
                    orientation = Channel(.057f, .062f, 0) > 200 && Channel(.057f, .062f, 2) < 70 &&
                        Channel(.93f, .89f, 2) > 200 && Channel(.93f, .89f, 0) < 70
                });
            }
        }
        if (Stopwatch.GetTimestamp() >= stopAt || (trial == "passive" && File.Exists("render-sampling-finish.request")))
        {
            if (trial == "passive") File.Delete("render-sampling-finish.request");
            Finish();
        }
    }

    private static object ReadLatest() => Sampler?.GetProperty("Latest", Internal).GetValue(null);

    private static long Epoch(object frame) =>
        (long)frame.GetType().GetField("Epoch", BindingFlags.Instance | BindingFlags.NonPublic).GetValue(frame);

    private static Vector2Int ReferenceSize(object frame)
    {
        int Read(string key) =>
            (int)frame.GetType().GetField(key, BindingFlags.Instance | BindingFlags.NonPublic).GetValue(frame);
        return new Vector2Int(Read("ReferenceWidth"), Read("ReferenceHeight"));
    }

    private static Vector2Int sizeBeforeScene;
    private static void GuardTick(object frame)
    {
        var now = Stopwatch.GetTimestamp();
        switch (guardPhase)
        {
            case 0 when frame != null:
                sizeBeforeScene = ReferenceSize(frame);
                epochBeforeFault = Epoch(frame);
                var scene = SceneManager.CreateScene("RealtimeVisionAlternate");
                bool switched = SceneManager.SetActiveScene(scene);
                stats.sameSizeSceneInvalidated = switched && ReadLatest() == null;
                guardPhase++;
                break;

            case 1 when frame != null:
                stats.sceneRecovered = Epoch(frame) > epochBeforeFault && ReferenceSize(frame) == sizeBeforeScene;
                epochBeforeFault = Epoch(frame);
                originalGame = EditorWindow.focusedWindow;
                otherWindow = EditorWindow.GetWindow<OtherWindow>(true, "Realtime Vision Fixture — Focus Guard", true);
                otherWindow.Focus();
                resumeAt = now + Stopwatch.Frequency / 3;
                guardPhase++;
                break;

            case 2 when now >= resumeAt:
                stats.focusInvalidated = EditorWindow.focusedWindow == otherWindow && frame == null;
                otherWindow.Close();
                otherWindow = null;
                originalGame?.Focus();
                guardPhase++;
                break;

            case 3 when frame != null:
                stats.focusRecovered = Epoch(frame) > epochBeforeFault;
                epochBeforeFault = Epoch(frame);
                EditorApplication.isPaused = true;
                resumeAt = now + Stopwatch.Frequency / 3;
                guardPhase++;
                break;

            case 4 when now >= resumeAt:
                stats.pauseInvalidated = EditorApplication.isPaused && frame == null;
                EditorApplication.isPaused = false;
                guardPhase++;
                break;

            case 5 when frame != null:
                stats.pauseRecovered = Epoch(frame) > epochBeforeFault;
                // Intentional fixture-only main-thread stall: the last image must age out
                // even when no editor or player callback can service a cleanup.
                System.Threading.Thread.Sleep(350);
                stats.stallExpired = ReadLatest() == null;
                resumeAt = Stopwatch.GetTimestamp();
                guardPhase++;
                break;

            case 6 when frame != null:
                var captured = (long)frame.GetType().GetField("CapturedTick", BindingFlags.Instance | BindingFlags.NonPublic)
                    .GetValue(frame);
                if (captured > resumeAt)
                {
                    stats.stallRecovered = true;
                    Finish();
                }
                break;
        }
    }

    private static void Finish()
    {
        if (trial == "guards")
        {
            if (otherWindow != null) otherWindow.Close();
            otherWindow = null;
            if (EditorApplication.isPaused) EditorApplication.isPaused = false;
        }
        if (Sampler != null)
        {
            if (trial != "passive") Sampler.GetMethod("Stop", Internal).Invoke(null, null);
            stats.stoppedFrameCleared = ReadLatest() == null;
            int Stat(string name) => (int)Sampler.GetProperty(name, Internal).GetValue(null);
            stats.submitted = Stat("Submitted");
            stats.pending = Stat("Pending");
            stats.dropped = Stat("Dropped");
            stats.errors = Stat("ReadbackErrors");
            stats.cpuSampleMs = (long)Sampler.GetProperty("CpuSampleTicks", Internal).GetValue(null) *
                1000.0 / Stopwatch.Frequency;
        }
        stats.lastTicks = Stopwatch.GetTimestamp();
        stats.elapsedSeconds = (stats.lastTicks - stats.firstTicks) / (double)Stopwatch.Frequency;
        File.WriteAllText(Report + ".tmp", JsonUtility.ToJson(stats));
        File.Move(Report + ".tmp", Report);
        stats = null;
    }
}
