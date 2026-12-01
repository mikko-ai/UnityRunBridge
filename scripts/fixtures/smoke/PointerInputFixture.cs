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
    private bool tracked;
    private readonly Observation observation = new Observation();

    private void Awake() => Application.runInBackground = true;

    [Serializable]
    private sealed class Observation
    {
        public int frame, width, height, down, held, moved, up;
        public bool pressed, focused, virtualPresent;
        public float displacement, targetChange;
        public string backend;
    }

    private void Update()
    {
        Vector2 point;
        bool down, held, up;
#if ENABLE_INPUT_SYSTEM
        observation.backend = "input-system";
        var mouse = Mouse.current;
        point = mouse == null ? Vector2.zero : mouse.position.ReadValue();
        down = mouse != null && mouse.leftButton.wasPressedThisFrame;
        held = mouse != null && mouse.leftButton.isPressed;
        up = mouse != null && mouse.leftButton.wasReleasedThisFrame;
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
        if (down)
        {
            previous = point;
            tracked = true;
            observation.down++;
        }
        if (tracked && held)
        {
            observation.held++;
            float delta = point.x - previous.x;
            if (Mathf.Abs(delta) > 0.1f)
            {
                observation.moved++;
                observation.displacement += delta;
                if (rotateCamera) target.Rotate(0f, delta * 0.1f, 0f, Space.World);
                else target.localPosition += Vector3.right * (delta * 0.01f);
            }
            previous = point;
        }
        if (up)
        {
            observation.up++;
            tracked = false;
        }
        observation.frame = Time.frameCount;
        observation.width = Screen.width;
        observation.height = Screen.height;
        observation.pressed = held;
        observation.focused = Application.isFocused;
        observation.targetChange = rotateCamera ? Quaternion.Angle(Quaternion.identity, target.rotation) : target.localPosition.x;
        File.WriteAllText("pointer-player.json", JsonUtility.ToJson(observation));
    }
}
