using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.SceneManagement;
#if ENABLE_INPUT_SYSTEM
using UnityEngine.InputSystem;
using UnityEngine.InputSystem.LowLevel;
#endif

// Test-side proof of the Unity editor event pipeline. No product code or system-wide OS input.
[InitializeOnLoad]
public static class PreparePointerInput
{
    private const string Ready = "game-view-ready.txt";
    private const string Trigger = "pointer-proof.request";
    private const BindingFlags Members = BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic;
    private static readonly MethodInfo Queue = typeof(EditorGUIUtility).GetMethod("QueueGameViewInputEvent", Members, null, new[] { typeof(Event) }, null);
    private static readonly System.Type GameView = typeof(EditorWindow).Assembly.GetType("UnityEditor.GameView");
    private static readonly System.Type PlayModeView = typeof(EditorWindow).Assembly.GetType("UnityEditor.PlayModeView");
    private static readonly MethodInfo MainPlayView = PlayModeView.GetMethod("GetMainPlayModeView", Members);
    private static EditorWindow view;
    private static EditorWindow alternateView;
    private static int step, lastFrame;
    private static bool move;
    private static bool active;
    private static Vector2 lastPoint;
    private static double focusDeadline;
    private static string backend;
#if ENABLE_INPUT_SYSTEM
    private static Mouse virtualMouse;
    private static Mouse foreignPointer;
#endif

#if UNITY_EDITOR_OSX
    private const string CoreGraphics = "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics";
    [DllImport(CoreGraphics)]
    [return: MarshalAs(UnmanagedType.I1)]
    private static extern bool CGPreflightPostEventAccess();
    [DllImport(CoreGraphics)]
    private static extern System.IntPtr CGEventCreateMouseEvent(System.IntPtr source, uint type, MacPoint point, uint button);
    [DllImport(CoreGraphics)]
    private static extern void CGEventPostToPid(int pid, System.IntPtr input);
    [DllImport("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")]
    private static extern void CFRelease(System.IntPtr value);
    [StructLayout(LayoutKind.Sequential)]
    private struct MacPoint { public double x, y; }
#endif

    private static readonly string Domain = System.Guid.NewGuid().ToString("N");

    static PreparePointerInput()
    {
        EditorApplication.update += Tick;
        AssemblyReloadEvents.beforeAssemblyReload += ObserveBeforeBenchmarkReload;
        if (File.Exists("vision-reload-requested.txt") && File.Exists("vision-reload-before.txt"))
        {
            File.Delete("vision-reload-requested.txt");
            File.WriteAllText("vision-reload-after.txt", Domain);
        }
    }

    private static void ObserveBeforeBenchmarkReload()
    {
        if (!File.Exists("vision-reload-requested.txt")) return;
        int held = 0;
#if ENABLE_INPUT_SYSTEM
        foreach (var device in InputSystem.devices)
            if (device is Mouse mouse && mouse.name.StartsWith("UnityRunBridgePointer", System.StringComparison.Ordinal) &&
                mouse.leftButton.isPressed) held++;
#endif
        File.WriteAllText("vision-reload-before.txt", $"{Domain},{held}");
    }

    public static void Setup()
    {
        if (File.Exists(Ready)) return;
        var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
        var camera = new GameObject("Camera", typeof(Camera));
        camera.transform.position = new Vector3(0, 0, -10);
        var cube = GameObject.CreatePrimitive(PrimitiveType.Cube);
        var fixture = new GameObject("PointerInputFixture").AddComponent<PointerInputFixture>();
        fixture.rotateCamera = File.Exists("rotate-camera.fixture");
        fixture.target = fixture.rotateCamera ? camera.transform : cube.transform;
        if (File.Exists("realtime-vision.fixture"))
        {
            // Only the realtime fixture project has this component; old smoke paths remain independent.
            var vision = System.Type.GetType("RealtimeVisionTarget, Assembly-CSharp");
            var component = fixture.gameObject.AddComponent(vision);
            vision.GetField("moving").SetValue(component, fixture.rotateCamera);
        }
        EditorSceneManager.SaveScene(scene, "Assets/Scenes/PointerInput.unity");
        foreach (var item in Resources.FindObjectsOfTypeAll(PlayModeView))
            if (item is EditorWindow window && !GameView.IsInstanceOfType(window)) window.Close();
        view = EditorWindow.GetWindow(GameView);
        view.Show();
        view.Focus();
        File.WriteAllText(Ready, "ready");
    }

    private static void Tick()
    {
        if (File.Exists("pointer-control.request"))
        {
            string command = File.ReadAllText("pointer-control.request");
            File.Delete("pointer-control.request");
            if (command == "inspect")
            {
#if ENABLE_INPUT_SYSTEM
                int count = 0;
                foreach (var device in InputSystem.devices)
                    if (device.name.StartsWith("UnityRunBridgePointer", System.StringComparison.Ordinal)) count++;
                File.WriteAllText("pointer-device-count.txt", count.ToString());
#else
                File.WriteAllText("pointer-device-count.txt", "unsupported");
#endif
                return;
            }
            if (!EditorApplication.isPlaying || EditorApplication.isPaused) return;
            if (command == "vision-script-reload" && File.Exists("realtime-vision-reload.fixture"))
            {
                File.WriteAllText("vision-reload-requested.txt", Domain);
                EditorUtility.RequestScriptReload();
                return;
            }
#if ENABLE_INPUT_SYSTEM
            if (File.Exists("realtime-vision-track.fixture") &&
                (command == "vision-preempt" || command == "vision-clear-preempt"))
            {
                if (command == "vision-preempt")
                {
                    foreignPointer = InputSystem.AddDevice<Mouse>("FixtureForeignPointer");
                    InputSystem.QueueStateEvent(foreignPointer,
                        new MouseState { position = new Vector2(5, 15) }.WithButton(MouseButton.Left, true));
                }
                else if (foreignPointer?.added == true)
                {
                    InputSystem.RemoveDevice(foreignPointer);
                    foreignPointer = null;
                }
                File.WriteAllText("pointer-preempt.txt", command);
                return;
            }
#endif
            if (command == "stall" || (File.Exists("realtime-vision-track.fixture") && command == "vision-stall"))
            {
                // Fixture-only fault injection: do not let the trajectory jump over a stalled player loop.
                System.Threading.Thread.Sleep(command == "stall" ? 6000 : 400);
                File.WriteAllText("pointer-stall.txt", "stalled");
                return;
            }
            if (command == "change-scene")
            {
                var before = SceneManager.GetActiveScene();
                var other = SceneManager.CreateScene("PointerFixtureAlternateScene");
                if (!SceneManager.SetActiveScene(other))
                {
                    File.WriteAllText("pointer-scene-change.txt", "unavailable");
                    return;
                }
                File.WriteAllText("pointer-scene-change.txt", $"{before.handle},{SceneManager.GetActiveScene().handle}");
                return;
            }
            if (command == "alternate-view")
            {
                const BindingFlags flags = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic;
                var original = MainPlayView?.Invoke(null, null) as EditorWindow;
                var size = original == null ? null : GameView.GetProperty("targetRenderSize", flags)?.GetValue(original);
                var resize = GameView.GetMethod("SetCustomResolution", flags, null, new[] { typeof(Vector2), typeof(string) }, null);
                if (!(size is Vector2 dimensions) || resize == null)
                {
                    File.WriteAllText("pointer-alternate-view.txt", "unavailable");
                    return;
                }
                alternateView = (EditorWindow)ScriptableObject.CreateInstance(GameView);
                alternateView.titleContent = new GUIContent("Pointer Fixture — Alternate Game View");
                alternateView.Show();
                resize.Invoke(alternateView, new object[] { dimensions, "Bridge alternate view" });
                alternateView.Focus();
                int originalId = original.GetInstanceID(), alternateId = alternateView.GetInstanceID();
                EditorApplication.delayCall += () => File.WriteAllText("pointer-alternate-view.txt",
                    $"{originalId},{alternateId},{EditorWindow.focusedWindow?.GetInstanceID() ?? 0}");
                return;
            }
            if (command == "close-alternate")
            {
                if (alternateView != null) alternateView.Close();
                alternateView = null;
                File.WriteAllText("pointer-alternate-closed.txt", "closed");
                return;
            }
            if (command == "blur")
                EditorWindow.GetWindow<PointerProbeOtherWindow>().Focus();
            else
            {
                var game = MainPlayView?.Invoke(null, null) as EditorWindow ?? EditorWindow.GetWindow(GameView);
                game.Show();
                game.Focus();
                if (command == "resize" || (File.Exists("realtime-vision.fixture") && command.StartsWith("vision-layout-")))
                {
                    const BindingFlags flags = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic;
                    var resize = GameView.GetMethod("SetCustomResolution", flags, null, new[] { typeof(Vector2), typeof(string) }, null);
                    var size = GameView.GetProperty("targetRenderSize", flags)?.GetValue(game);
                    var next = size is Vector2 previous && previous == new Vector2(720, 540)
                        ? new Vector2(800, 600) : new Vector2(720, 540);
                    if (command == "vision-layout-640x480") next = new Vector2(640, 480);
                    if (command == "vision-layout-480x640") next = new Vector2(480, 640);
                    if (resize == null)
                    {
                        File.WriteAllText("pointer-resize.txt", "unsupported");
                        return;
                    }
                    resize.Invoke(game, new object[] { next, "Bridge pointer safety" });
                    File.WriteAllText("pointer-resize.txt", $"{(int)next.x}x{(int)next.y}");
                }
            }
            var focusedWindow = EditorWindow.focusedWindow;
            File.WriteAllText("pointer-focus.txt", $"active={UnityEditorInternal.InternalEditorUtility.isApplicationActive}, " +
                $"focused={focusedWindow?.GetType().Name}, focusedId={focusedWindow?.GetInstanceID()}, " +
                $"mainId={(MainPlayView?.Invoke(null, null) as EditorWindow)?.GetInstanceID()}");
            return;
        }
        if (!EditorApplication.isPlaying || EditorApplication.isPaused) return;
        if (!active)
        {
            if (!File.Exists(Trigger)) return;
            string[] request = File.ReadAllText(Trigger).Split(':');
            backend = request[0];
            move = request[1] == "drag";
            File.Delete(Trigger);
            if (backend == "queue" && Queue == null)
            {
                File.WriteAllText("pointer-driver.txt", "queue_unavailable");
                return;
            }
            if (backend == "input-system")
            {
#if ENABLE_INPUT_SYSTEM
                if (virtualMouse == null || !virtualMouse.added)
                    virtualMouse = InputSystem.AddDevice<Mouse>("FixtureMouse");
#else
                File.WriteAllText("pointer-driver.txt", "input_system_not_active");
                return;
#endif
            }
#if UNITY_EDITOR_OSX
            if (backend == "mac-targeted" && !CGPreflightPostEventAccess())
            {
                File.WriteAllText("pointer-driver.txt", "native_post_permission_missing");
                return;
            }
#else
            if (backend == "mac-targeted")
            {
                File.WriteAllText("pointer-driver.txt", "native_post_unsupported");
                return;
            }
#endif
            var focused = EditorWindow.focusedWindow;
            view = GameView.IsInstanceOfType(focused) ? focused : EditorWindow.GetWindow(GameView);
            view.Focus();
            active = true;
            lastFrame = Time.frameCount;
            focusDeadline = EditorApplication.timeSinceStartup + 2;
            step = 0;
            return;
        }
        if (Time.frameCount <= lastFrame + 1) return;
        lastFrame = Time.frameCount;
        // This fixture distinguishes player delivery from foreground validation.
        // The virtual device cannot write OS events; production must separately guard Game View identity/focus.
        if (backend != "input-system" && EditorWindow.focusedWindow != view)
        {
            if (step == 0 && EditorApplication.timeSinceStartup < focusDeadline) return;
            if (step > 0 && step < 7) Send(EventType.MouseUp, lastPoint);
            File.WriteAllText("pointer-driver.txt", "focus_lost: " + EditorWindow.focusedWindow?.GetType().Name);
            active = false;
            return;
        }
        if (backend == "mac-targeted" && !UnityEditorInternal.InternalEditorUtility.isApplicationActive)
        {
            if (step > 0 && step < 7) Send(EventType.MouseUp, lastPoint);
            File.WriteAllText("pointer-driver.txt", "application_not_foreground");
            active = false;
            return;
        }
        var center = backend == "queue" || backend == "input-system" ? new Vector2(Screen.width * 0.35f, Screen.height * 0.5f)
            : new Vector2(view.position.width * .30f, view.position.height * .55f);
        if (step == 0) Send(EventType.MouseDown, center);
        else if (move && step <= 5) Send(EventType.MouseDrag, center + Vector2.right * (step * 14));
        else if (step == 6) Send(EventType.MouseUp, lastPoint);
        else if (step == 7)
        {
            File.WriteAllText("pointer-driver.txt", "dispatched");
            active = false;
        }
        step++;
    }

    private static void Send(EventType type, Vector2 point)
    {
#if ENABLE_INPUT_SYSTEM
        if (backend == "input-system")
        {
            var state = new MouseState { position = point, delta = type == EventType.MouseDrag
                    ? point - lastPoint : Vector2.zero };
            if (type != EventType.MouseUp) state = state.WithButton(MouseButton.Left);
            InputSystem.QueueStateEvent(virtualMouse, state);
            lastPoint = point;
            return;
        }
#endif
#if UNITY_EDITOR_OSX
        if (backend == "mac-targeted")
        {
            var screen = view.position.position + point;
            uint mouseType = type == EventType.MouseDown ? 1u : type == EventType.MouseUp ? 2u : 6u;
            var native = CGEventCreateMouseEvent(System.IntPtr.Zero, mouseType,
                new MacPoint { x = screen.x, y = screen.y }, 0);
            if (native == System.IntPtr.Zero) throw new System.InvalidOperationException("Unable to allocate fixture pointer event");
            try { CGEventPostToPid(System.Diagnostics.Process.GetCurrentProcess().Id, native); }
            finally { CFRelease(native); }
            lastPoint = point;
            return;
        }
#endif
        var input = new Event { type = type, button = 0, mousePosition = point, clickCount = 1,
            delta = type == EventType.MouseDrag ? point - lastPoint : Vector2.zero };
        if (backend == "window") view.SendEvent(input);
        else Queue.Invoke(null, new object[] { input });
        lastPoint = point;
    }
}

internal sealed class PointerProbeOtherWindow : EditorWindow { }
