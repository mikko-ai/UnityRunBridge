using System;
using System.IO;
using UnityEngine;
#if ENABLE_INPUT_SYSTEM
using UnityEngine.InputSystem;
#endif

// Reads actual player input. The test driver never calls this component to move anything.
public sealed class PointerInputFixture : MonoBehaviour
{
    public bool rotateCamera;
    public Transform target;
    private Vector2 previous;
    private bool tracked, visionTrace, reloadTrace;
    private int previousMouseId = -2;
    private Vector3 initialPosition;
    private Quaternion initialRotation;
    private float signedCameraMovement;
    private readonly Observation observation = new Observation();

    private void Awake()
    {
        Application.runInBackground = true;
        visionTrace = File.Exists("realtime-vision-track.fixture");
        reloadTrace = File.Exists("realtime-vision-reload.fixture");
        initialPosition = target.localPosition;
        initialRotation = target.localRotation;
    }

    // Called only when creating a new measurement window, before its cue or input.
    public void ResetBenchmarkPose()
    {
        target.localPosition = initialPosition;
        target.localRotation = initialRotation;
        signedCameraMovement = 0;
    }

    [Serializable]
    private sealed class Observation
    {
        public int frame, width, height, down, held, moved, up;
        public bool pressed, focused, virtualPresent;
        public float displacement, targetChange;
        public long firstDownTick, firstMoveTick, lastUpTick;
        public string backend;
    }

    [Serializable]
    private sealed class VisionInput
    {
        public int frame;
        public long tick;
        public string state;
        public float delta, target, x, y;
        public bool virtualSource;
    }

    [Serializable]
    private sealed class MouseOwnership
    {
        public int frame, id;
        public long tick;
        public string name, layout;
        public bool native, pressed;
        public Vector2 position;
    }

#if ENABLE_INPUT_SYSTEM
    private static Mouse reloadMouse;
    private static bool reloadHeld;
    private static string reloadDomain;

    private static void WatchReloadRemoval(Mouse mouse)
    {
        if (reloadMouse != null) return;
        reloadMouse = mouse;
        reloadHeld = true;
        // Arm from the player loop: the Editor update can see a separate Input System state.
        InputSystem.onAfterUpdate += TrackReloadHold;
        InputSystem.onDeviceChange += RecordReloadRemoval;
    }

    private static void TrackReloadHold()
    {
        if (reloadMouse != null && reloadMouse.added)
            reloadHeld = reloadMouse.leftButton.isPressed;
    }

    private static void RecordReloadRemoval(InputDevice device, InputDeviceChange change)
    {
        if (device != reloadMouse || change != InputDeviceChange.Removed) return;
        InputSystem.onDeviceChange -= RecordReloadRemoval;
        InputSystem.onAfterUpdate -= TrackReloadHold;
        // The public removal event can run after the device's controls become unreadable.
        // Use the last processed Input System state and prove the synchronous removal path.
        bool reloadCallback = false, bridgeReload = false;
        foreach (var frame in new System.Diagnostics.StackTrace(false).GetFrames())
        {
            var method = frame.GetMethod();
            string type = method?.DeclaringType?.FullName;
            reloadCallback |= type == "UnityEditor.AssemblyReloadEvents" && method.Name == "OnBeforeAssemblyReload";
            bridgeReload |= type == "Mk.UnityAgentBridge.Editor.Interaction.RealtimeGestureController" &&
                            method.Name == "OnReload";
        }
        if (!File.Exists("vision-reload-requested.txt")) return;
        reloadDomain = File.ReadAllText("vision-reload-requested.txt");
        File.WriteAllText("vision-reload-removal.txt",
            $"{reloadDomain},{reloadHeld},{reloadCallback},{bridgeReload}");
    }
#endif

    private void Update()
    {
        Vector2 point;
        bool down, held, up;
        bool virtualSource = false;
#if ENABLE_INPUT_SYSTEM
        observation.backend = "input-system";
        var mouse = Mouse.current;
        virtualSource = mouse != null && mouse.name.StartsWith("UnityRunBridgePointer", StringComparison.Ordinal);
        point = mouse == null ? Vector2.zero : mouse.position.ReadValue();
        down = mouse != null && mouse.leftButton.wasPressedThisFrame;
        held = mouse != null && mouse.leftButton.isPressed;
        up = mouse != null && mouse.leftButton.wasReleasedThisFrame;
        if (reloadTrace && down && virtualSource) WatchReloadRemoval(mouse);
        int mouseId = mouse?.deviceId ?? -1;
        if (visionTrace && mouseId != previousMouseId)
        {
            previousMouseId = mouseId;
            var change = new MouseOwnership
            {
                id = mouseId, frame = Time.frameCount, tick = System.Diagnostics.Stopwatch.GetTimestamp(),
                name = mouse?.name, layout = mouse?.layout, native = mouse?.native ?? false,
                pressed = held, position = point,
            };
            File.AppendAllText("vision-pointer-ownership.jsonl", JsonUtility.ToJson(change) + "\n");
        }
        observation.virtualPresent = false;
        foreach (var device in InputSystem.devices)
            if (device.name.StartsWith("UnityRunBridgePointer", StringComparison.Ordinal))
                observation.virtualPresent = true;
#elif ENABLE_LEGACY_INPUT_MANAGER
        observation.backend = "legacy";
        point = Input.mousePosition;
        down = Input.GetMouseButtonDown(0);
        held = Input.GetMouseButton(0);
        up = Input.GetMouseButtonUp(0);
#else
        observation.backend = "unsupported";
        point = Vector2.zero;
        down = held = up = false;
#endif
        float traceDelta = 0;
        if (down)
        {
            previous = point;
            tracked = true;
            observation.down++;
            if (observation.firstDownTick == 0) observation.firstDownTick = System.Diagnostics.Stopwatch.GetTimestamp();
        }
        if (tracked && held)
        {
            observation.held++;
            float delta = point.x - previous.x;
            if (Mathf.Abs(delta) > 0.1f)
            {
                traceDelta = delta;
                observation.moved++;
                if (observation.firstMoveTick == 0) observation.firstMoveTick = System.Diagnostics.Stopwatch.GetTimestamp();
                observation.displacement += delta;
                if (rotateCamera)
                {
                    float previousAngle = target.eulerAngles.y;
                    target.Rotate(0f, delta * 0.1f, 0f, Space.World);
                    signedCameraMovement += Mathf.DeltaAngle(previousAngle, target.eulerAngles.y);
                }
                else target.localPosition += Vector3.right * (delta * 0.01f);
            }
            previous = point;
        }
        if (up)
        {
            observation.up++;
            observation.lastUpTick = System.Diagnostics.Stopwatch.GetTimestamp();
            tracked = false;
        }
        observation.frame = Time.frameCount;
        observation.width = Screen.width;
        observation.height = Screen.height;
        observation.pressed = held;
        observation.focused = Application.isFocused;
        observation.targetChange = rotateCamera ? Quaternion.Angle(Quaternion.identity, target.rotation) : target.localPosition.x;
        if (visionTrace && (down || up || traceDelta != 0))
        {
            var line = new VisionInput
            {
                frame = Time.frameCount, tick = System.Diagnostics.Stopwatch.GetTimestamp(),
                state = down ? "down" : up ? "up" : "move", delta = traceDelta, virtualSource = virtualSource,
                x = point.x, y = point.y,
                target = rotateCamera ? signedCameraMovement : target.localPosition.x,
            };
            File.AppendAllText("vision-player-input.jsonl", JsonUtility.ToJson(line) + "\n");
        }
        File.WriteAllText("pointer-player.json", JsonUtility.ToJson(observation));
    }
}
