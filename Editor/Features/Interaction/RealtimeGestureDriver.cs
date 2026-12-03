using System;
using Mk.UnityAgentBridge.Editor.Contracts;
using UnityEngine;

namespace Mk.UnityAgentBridge.Editor.Interaction
{
    // Synchronous, single-owner player-frame state machine. The controller owns the route and viewport checks.
    internal sealed class RealtimeGestureDriver
    {
        internal readonly struct Observation
        {
            internal readonly long FrameId, CapturedTick;
            internal readonly Vector2 Position;
            internal readonly double? Score;

            internal Observation(long frameId, long capturedTick, Vector2 position, double? score = null)
            {
                FrameId = frameId;
                CapturedTick = capturedTick;
                Position = position;
                Score = score;
            }
        }

        private const int ObservationTimeoutMs = 160;
        private const int PlayerStallMs = 125;
        private const int MaxHoldMs = 30000;
        private readonly IGameViewPointerBackend backend;
        private readonly long clockHz, started;
        private int lastPlayerFrame, releaseFrame;
        private long lastAdvance, lastObservationTick;
        private Observation? pending;
        private Vector2 position;
        private IGameViewPointerDevice device;

        internal bool Releasing { get; private set; }
        internal bool HasPending => pending.HasValue;
        internal bool ReleaseQueued { get; private set; }
        internal bool Finished { get; private set; }
        internal bool DeviceRemoved { get; private set; }
        internal string Error { get; private set; }
        internal long LastAcceptedFrame { get; private set; }
        internal long LastQueuedFrame { get; private set; }
        internal long LastQueuedTick { get; private set; }
        internal Observation? LastQueuedObservation { get; private set; }
        internal int Queued { get; private set; }
        internal int Superseded { get; private set; }
        internal int Expired { get; private set; }

        internal RealtimeGestureDriver(IGameViewPointerBackend backend, long clockHz, long now, int frame,
            Observation first)
        {
            this.backend = backend;
            this.clockHz = clockHz;
            started = lastAdvance = now;
            lastPlayerFrame = frame;
            pending = first;
            LastAcceptedFrame = first.FrameId;
            lastObservationTick = first.CapturedTick;
        }

        internal bool TryOffer(Observation observation)
        {
            if (Finished || Releasing || observation.FrameId <= LastAcceptedFrame ||
                observation.CapturedTick < lastObservationTick)
                return false;
            if (pending.HasValue) Superseded++;
            pending = observation;
            lastObservationTick = observation.CapturedTick;
            LastAcceptedFrame = observation.FrameId;
            return true;
        }

        internal void RequestRelease()
        {
            if (Finished) return;
            pending = null;
            Releasing = true;
            if (device == null) Finish(null);
        }

        internal bool CheckHealth(long now)
        {
            if (Finished) return false;
            // Check against wall time before advancing even when the editor returns in a new player frame.
            if (Elapsed(lastAdvance, now) >= PlayerStallMs)
                Finish("gesture_frame_stalled");
            else if (Elapsed(started, now) >= MaxHoldMs)
                Finish("vision_control_hold_expired");
            else if (!Releasing && Elapsed(lastObservationTick, now) >= ObservationTimeoutMs)
                Finish("vision_control_observation_timeout");
            else if (device != null && !device.IsCurrent)
                Finish("pointer_device_changed");
            return !Finished;
        }

        internal bool Step(long now, int frame, Func<long, long, bool> isFresh)
        {
            if (!CheckHealth(now) || frame <= lastPlayerFrame) return false;
            lastPlayerFrame = frame;
            lastAdvance = now;
            try
            {
                if (Releasing)
                {
                    if (!ReleaseQueued)
                    {
                        device.Send(position, false);
                        ReleaseQueued = true;
                        releaseFrame = frame;
                        return true;
                    }
                    if (frame - releaseFrame >= 2)
                        Finish(null);
                    return false;
                }
                if (!pending.HasValue) return false;
                var next = pending.Value;
                pending = null;
                if (!isFresh(next.CapturedTick, now))
                {
                    Expired++;
                    // Never press from stale pixels. Under an existing hold, one expired move is dropped;
                    // the capture-clock watchdog still stops the hold if no new fresh observation arrives.
                    if (device == null) Finish("vision_frame_stale");
                    return false;
                }
                device ??= backend.Open();
                device.Send(next.Position, true);
                position = next.Position;
                LastQueuedFrame = next.FrameId;
                LastQueuedTick = now;
                LastQueuedObservation = next;
                Queued++;
                return true;
            }
            catch (Exception)
            {
                Finish("pointer_backend_error");
                return false;
            }
        }

        internal void Finish(string error)
        {
            if (Finished) return;
            Finished = true;
            pending = null;
            Error = error;
            // An unsafe context must not receive a new input event, even a release at a stale position.
            // Device removal prevents a stuck hold; it does not claim a player consumed an up event.
            try
            {
                device?.Dispose();
                DeviceRemoved = true;
            }
            catch (Exception)
            {
                Error = "pointer_release_failed";
            }
        }

        private double Elapsed(long tick, long now) => (now - tick) * 1000d / clockHz;
    }
}
