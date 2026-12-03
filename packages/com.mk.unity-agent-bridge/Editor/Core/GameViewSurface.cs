using System;
using System.Reflection;
using UnityEditor;
using UnityEngine;

namespace Mk.UnityAgentBridge.Editor
{
    internal static class GameViewSurface
    {
        // In an Editor callback Screen can describe the surrounding panel, not the rendered game.
        private static readonly Type PlayModeViewType = typeof(EditorWindow).Assembly.GetType("UnityEditor.PlayModeView");
        private static readonly MethodInfo GetMainPlayModeView =
            PlayModeViewType?.GetMethod("GetMainPlayModeView", BindingFlags.Static | BindingFlags.NonPublic);
        private static readonly FieldInfo TargetTexture =
            PlayModeViewType?.GetField("m_TargetTexture", BindingFlags.Instance | BindingFlags.NonPublic);
        private static readonly Type GameViewType = typeof(EditorWindow).Assembly.GetType("UnityEditor.GameView");
        private static readonly PropertyInfo TargetDisplay = PlayModeViewType?.GetProperty("targetDisplay",
            BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);

        internal static RenderTexture Find()
        {
            return Find(out _);
        }

        internal static RenderTexture Find(out EditorWindow view)
        {
            view = GetMainPlayModeView?.Invoke(null, null) as EditorWindow;
            return FindSurface(view);
        }

        internal static bool TryCaptureTarget(EditorWindow view, RenderTexture surface, out GestureTarget target)
        {
            target = default;
            if (view == null || view.GetType() != GameViewType || surface == null || !IsPrimaryDisplay(view))
                return false;
            target = new GestureTarget(view, surface);
            return true;
        }

        private static bool IsPrimaryDisplay(EditorWindow view) =>
            TargetDisplay?.GetValue(view) is int display && display == 0;

        private static RenderTexture FindSurface(EditorWindow view)
        {
            var surface = view != null ? TargetTexture?.GetValue(view) as RenderTexture : null;
            return surface != null && surface.IsCreated() ? surface : null;
        }

        internal static bool TryFocusExistingMain(out string error)
        {
            error = "game_view_application_background";
            if (Application.isBatchMode || !UnityEditorInternal.InternalEditorUtility.isApplicationActive)
                return false;
            var view = GetMainPlayModeView?.Invoke(null, null) as EditorWindow;
            error = "game_view_not_primary";
            if (view == null || view.GetType() != GameViewType)
                return false;
            error = "game_view_display_unsupported";
            if (!IsPrimaryDisplay(view))
                return false;
            error = "game_view_application_background";
            if (!UnityEditorInternal.InternalEditorUtility.isApplicationActive)
                return false;
            // Operate on this existing dock tab only; never launch/activate the application or show a new window.
            if (EditorWindow.focusedWindow != view)
                view.Focus();
            error = null;
            return true;
        }

        // No Screen fallback or Device Simulator mapping for coordinate-driven player input.
        internal static bool TrySampleFocused(out GestureTarget target, out string error)
        {
            target = default;
            error = "game_view_application_background";
            if (!UnityEditorInternal.InternalEditorUtility.isApplicationActive)
                return false;
            error = "game_view_not_focused";
            var view = EditorWindow.focusedWindow;
            if (view == null || view.GetType() != GameViewType)
                return false;
            error = "game_view_not_primary";
            if (view != (GetMainPlayModeView?.Invoke(null, null) as EditorWindow))
                return false;
            var surface = FindSurface(view);
            error = "game_view_unavailable";
            if (surface == null)
                return false;
            error = "game_view_display_unsupported";
            if (!IsPrimaryDisplay(view))
                return false;
            error = "game_view_pointer_locked";
            if (Cursor.lockState == CursorLockMode.Locked)
                return false;
            target = new GestureTarget(view, surface);
            error = null;
            return true;
        }

        internal readonly struct GestureTarget
        {
            internal readonly Vector2Int Size;
            private readonly int windowId, textureId;
            private readonly Rect windowPosition;

            internal GestureTarget(EditorWindow view, RenderTexture surface)
                : this(new Vector2Int(surface.width, surface.height), view.GetInstanceID(),
                    surface.GetInstanceID(), view.position)
            {
            }

            internal GestureTarget(Vector2Int size, int windowId, int textureId, Rect windowPosition)
            {
                Size = size;
                this.windowId = windowId;
                this.textureId = textureId;
                this.windowPosition = windowPosition;
            }

            internal bool Matches(GestureTarget other) => Size == other.Size && windowId == other.windowId
                && textureId == other.textureId && windowPosition == other.windowPosition;
        }

        internal static Viewport SampleViewport()
        {
            var surface = Find();
            return surface != null
                ? new Viewport(new Vector2Int(surface.width, surface.height), surface.GetInstanceID())
                : new Viewport(new Vector2Int(Screen.width, Screen.height), 0);
        }

        internal readonly struct Viewport
        {
            internal readonly Vector2Int Size;
            private readonly int surfaceId;

            internal Viewport(Vector2Int size, int surfaceId)
            {
                Size = size;
                this.surfaceId = surfaceId;
            }

            internal bool Contains(Vector2 point) =>
                point.x >= 0 && point.x < Size.x && point.y >= 0 && point.y < Size.y;

            internal bool Matches(Viewport current) => Size == current.Size && surfaceId == current.surfaceId;
        }
    }
}
