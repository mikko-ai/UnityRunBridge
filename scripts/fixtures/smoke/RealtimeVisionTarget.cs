using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using UnityEngine;
#if ENABLE_INPUT_SYSTEM
using UnityEngine.InputSystem;
using UnityEngine.InputSystem.LowLevel;
#endif

// Fixture-only rendered truth. The detector receives the pixels, not this component or its logs.
public sealed class RealtimeVisionTarget : MonoBehaviour
{
    private static readonly int[] Directions = { -1, 1 };
    private System.Random sequence;
    private int segment = -1, direction, phaseOrigin;
    private double lastUpdate;
    public bool moving;
    private bool controlledCue, cueWritten, continuous, tracking, trackHidden;
    private float trackFrom, trackTo, trackX;
    private double trackStart, trackDuration;
    private int trackSegment, recordedSegment;
    private System.Random trackRandom;
    private int cueFrame = -1;
    private bool benchmark;
    private Trial trial;
    private double trialShowAt, trialStopAt;
    private static readonly int[] Pattern = { 1, 0, 1, 1, 0, 1, 0, 0, 1, 1, 1, 0, 0, 0, 1, 0 };
    public static long LastFrameTick { get; private set; }
    public static float LastFrameMs { get; private set; }

    [Serializable]
    private sealed class Trial
    {
        public int seed, sign, width, height, cueFrame;
        public long clockHz = Stopwatch.Frequency;
        public long cueTick, stopTick, managedBefore, managedAfter, unityBefore, unityAfter;
        public List<FrameClock> frames = new List<FrameClock>(66);
        public List<PointerSignal> externalMouseEvents = new List<PointerSignal>(8);
        public List<PointerSignal> currentMouseTransitions = new List<PointerSignal>(8);
        public int externalMouseEventCount;
    }

    [Serializable]
    private struct PointerSignal
    {
        public long tick;
        public string kind;
        public string motion;
    }

    [Serializable]
    private sealed class FrameClock
    {
        public int id;
        public long updateTick, visibleTick;
        public float frameMs;
    }

    private void Awake()
    {
        sequence = new System.Random(moving ? 311 : 997);
        controlledCue = File.Exists("realtime-vision-action.fixture");
        continuous = File.Exists("realtime-vision-track.fixture");
        benchmark = File.Exists("realtime-vision-benchmark.fixture");
#if ENABLE_INPUT_SYSTEM
        if (benchmark) InputSystem.onEvent += ObserveMouseEvent;
#endif
        Application.targetFrameRate = 60;
        phaseOrigin = Time.frameCount;
    }

#if ENABLE_INPUT_SYSTEM
    private void OnDestroy()
    {
        if (benchmark) InputSystem.onEvent -= ObserveMouseEvent;
    }

    private static string MouseKind(Mouse mouse)
    {
        if (mouse == null) return "none";
        if (mouse.native) return "native";
        return mouse.name.StartsWith("UnityRunBridgePointer", StringComparison.Ordinal) ? "bridge" : "other-virtual";
    }

    // Record only categories and local time, never pointer values or button contents.
    private void ObserveMouseEvent(InputEventPtr evt, InputDevice device)
    {
        if (trial == null || !(device is Mouse mouse)) return;
        if (!evt.IsA<StateEvent>() && !evt.IsA<DeltaStateEvent>()) return;
        string kind = MouseKind(mouse);
        if (kind == "bridge") return;
        trial.externalMouseEventCount++;
        if (trial.externalMouseEvents.Count < 32)
        {
            // A native state event does not necessarily include movement. Keep that distinction
            // diagnostic-only; it must not change the production ownership check.
            bool hasDelta = mouse.delta.ReadValueFromEvent(evt, out Vector2 delta);
            bool hasPosition = mouse.position.ReadValueFromEvent(evt, out _);
            bool moved = (hasDelta && delta.sqrMagnitude > 0) ||
                         (hasPosition && mouse.position.HasValueChangeInEvent(evt));
            trial.externalMouseEvents.Add(new PointerSignal {
                tick = Stopwatch.GetTimestamp(), kind = kind,
                motion = moved ? "motion" : (hasDelta || hasPosition) ? "no_motion" : "not_in_event",
            });
        }
    }

    private static void SampleMouseOwner(Trial current, long tick)
    {
        string kind = MouseKind(Mouse.current);
        var changes = current.currentMouseTransitions;
        if (changes.Count < 32 && (changes.Count == 0 || kind != changes[changes.Count - 1].kind))
            changes.Add(new PointerSignal { tick = tick, kind = kind });
    }
#endif

    private void Update()
    {
        var now = Time.realtimeSinceStartupAsDouble;
        LastFrameMs = lastUpdate > 0 ? (float)((now - lastUpdate) * 1000) : 0;
        lastUpdate = now;
        LastFrameTick = System.Diagnostics.Stopwatch.GetTimestamp();
        if (benchmark) RunBenchmarkWindow(now);
        if (controlledCue && cueFrame < 0 && File.Exists("vision-cue.request"))
        {
            File.Delete("vision-cue.request");
            cueFrame = Time.frameCount;
        }
        if (continuous)
        {
            if (File.Exists("vision-track.request"))
            {
                int seed = int.Parse(File.ReadAllText("vision-track.request"));
                File.Delete("vision-track.request");
                File.WriteAllText("vision-track-truth.jsonl", "");
                trackRandom = new System.Random(seed);
                tracking = true;
                trackHidden = false;
                trackSegment = 0;
                recordedSegment = -1;
                trackTo = trackRandom.Next(2) == 0 ? .28f : .72f;
                AdvanceTrack(now);
            }
            if (File.Exists("vision-track-hide.request"))
            {
                File.Delete("vision-track-hide.request");
                trackHidden = true;
            }
            if (tracking && now - trackStart >= trackDuration) AdvanceTrack(now);
            if (tracking) trackX = Mathf.Lerp(trackFrom, trackTo, (float)((now - trackStart) / trackDuration));
        }
        int slot = (Time.frameCount - phaseOrigin) / 30;
        if (slot != segment)
        {
            segment = slot;
            direction = Directions[sequence.Next(Directions.Length)];
        }
    }

    private void RunBenchmarkWindow(double now)
    {
        if (trial == null && File.Exists("vision-benchmark.request"))
        {
            int seed = int.Parse(File.ReadAllText("vision-benchmark.request"));
            File.Delete("vision-benchmark.request");
            GetComponent<PointerInputFixture>().ResetBenchmarkPose();
            trackRandom = new System.Random(seed);
            trial = new Trial {
                seed = seed, width = Screen.width, height = Screen.height,
                managedBefore = GC.GetTotalMemory(false),
                unityBefore = UnityEngine.Profiling.Profiler.GetTotalAllocatedMemoryLong(),
            };
            trialShowAt = now + .045 + trackRandom.NextDouble() * .060;
            trialStopAt = trialShowAt + .90;
        }
        if (trial == null) return;
#if ENABLE_INPUT_SYSTEM
        SampleMouseOwner(trial, LastFrameTick);
#endif
        if (trial.cueTick == 0 && !tracking && now >= trialShowAt)
        {
            tracking = true;
            trackHidden = false;
            trackSegment = 0;
            recordedSegment = -1;
            trackTo = trackRandom.Next(2) == 0 ? .28f : .72f;
            AdvanceTrack(now);
            trial.sign = trackTo > trackFrom ? 1 : -1;
        }
        if (now >= trialStopAt)
        {
            tracking = false;
            trackHidden = true;
            trial.stopTick = Stopwatch.GetTimestamp();
            trial.managedAfter = GC.GetTotalMemory(false);
            trial.unityAfter = UnityEngine.Profiling.Profiler.GetTotalAllocatedMemoryLong();
            File.WriteAllText("vision-benchmark-window.tmp", JsonUtility.ToJson(trial));
            File.Move("vision-benchmark-window.tmp", "vision-benchmark-window.json");
            trial = null;
            return;
        }
        trial.frames.Add(new FrameClock { id = Time.frameCount, frameMs = LastFrameMs, updateTick = LastFrameTick });
    }

    private void AdvanceTrack(double now)
    {
        trackSegment++;
        trackFrom = trackTo;
        trackTo = trackFrom < .5f ? .72f : .28f;
        trackStart = now;
        trackDuration = .49 + trackRandom.NextDouble() * .27;
    }

    private void OnGUI()
    {
        if (Event.current.type != EventType.Repaint) return;
        if (trial != null && trial.frames.Count > 0)
        {
            var frame = trial.frames[trial.frames.Count - 1];
            if (frame.id == Time.frameCount && frame.visibleTick == 0)
                frame.visibleTick = Stopwatch.GetTimestamp();
        }
        var old = GUI.color;
        var white = Texture2D.whiteTexture;
        void Rect(float x, float y, float w, float h, Color color)
        {
            GUI.color = color;
            GUI.DrawTexture(new Rect(Screen.width * x, Screen.height * y, Screen.width * w, Screen.height * h), white);
        }

        Rect(.035f, .035f, .045f, .055f, Color.red); // Asymmetric orientation mark.
        Rect(.90f, .86f, .060f, .055f, Color.blue);
        for (var i = 0; i < 16; i++)
            Rect(.09f + i * .036f, .035f, .031f, .055f, (Time.frameCount & (1 << i)) != 0 ? Color.white : Color.black);

        if (continuous)
        {
            if (tracking && !trackHidden)
            {
                float cell = Mathf.Max(Screen.width, Screen.height) / 64f;
                for (int i = 0; i < Pattern.Length; i++)
                    Rect(trackX + ((i % 4) - 2) * cell / Screen.width, .57f + ((i / 4) - 2) * cell / Screen.height,
                        cell / Screen.width, cell / Screen.height, Pattern[i] == 1 ? Color.green : Color.magenta);
                if (recordedSegment != trackSegment)
                {
                    recordedSegment = trackSegment;
                    long tick = System.Diagnostics.Stopwatch.GetTimestamp();
                    if (trial != null && trial.cueTick == 0)
                    {
                        trial.cueFrame = Time.frameCount;
                        trial.cueTick = tick;
                    }
                    int sign = trackTo > trackFrom ? 1 : -1;
                    if (!benchmark)
                        File.AppendAllText("vision-track-truth.jsonl",
                            $"{{\"segment\":{recordedSegment},\"frame\":{Time.frameCount},\"tick\":{tick},\"sign\":{sign}}}\n");
                }
            }
        }
        else if (controlledCue && cueFrame >= 0 && Time.frameCount - cueFrame < 12)
        {
            for (int i = 0; i < Pattern.Length; i++)
                Rect(.45f + (i % 4) * .025f, .73f + (i / 4) * .025f, .025f, .025f,
                    Pattern[i] == 1 ? Color.green : Color.magenta);
            if (!cueWritten)
            {
                cueWritten = true;
                File.WriteAllText("vision-cue-tick.txt", System.Diagnostics.Stopwatch.GetTimestamp().ToString());
            }
        }
        else if (!controlledCue && moving)
            Rect(.45f + direction * .25f, .39f, .10f, .09f, Color.green);
        else if (!controlledCue && (Time.frameCount - phaseOrigin) % 90 < 12)
            Rect(.45f, .73f, .10f, .09f, Color.green);
        GUI.color = old;
    }
}
