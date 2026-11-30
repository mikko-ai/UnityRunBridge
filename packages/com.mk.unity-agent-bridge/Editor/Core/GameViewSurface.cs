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

        internal static RenderTexture Find()
        {
            var view = GetMainPlayModeView?.Invoke(null, null) as EditorWindow;
            var surface = view != null ? TargetTexture?.GetValue(view) as RenderTexture : null;
            return surface != null && surface.IsCreated() ? surface : null;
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
