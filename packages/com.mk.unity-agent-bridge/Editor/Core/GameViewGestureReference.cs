using System;
using UnityEditor;
using UnityEngine.SceneManagement;

namespace Mk.UnityAgentBridge.Editor
{
    internal sealed class GameViewGestureReference
    {
        internal static readonly GameViewGestureReference Current = new GameViewGestureReference();

        private string latestToken, sessionId;
        private int sceneHandle;
        private GameViewSurface.GestureTarget target;

        static GameViewGestureReference()
        {
            SceneManager.activeSceneChanged += (_, __) => Current.Invalidate();
            SceneManager.sceneLoaded += (_, __) => Current.Invalidate();
            SceneManager.sceneUnloaded += _ => Current.Invalidate();
            EditorApplication.playModeStateChanged += _ => Current.Invalidate();
        }

        internal string Issue(GameViewSurface.GestureTarget reference, string session, int scene)
        {
            target = reference;
            sessionId = session;
            sceneHandle = scene;
            return latestToken = Guid.NewGuid().ToString("N");
        }

        internal bool Matches(string token, GameViewSurface.GestureTarget current, string session, int scene) =>
            latestToken != null && latestToken == token && sceneHandle == scene && sessionId == session
            && target.Matches(current);

        internal void Invalidate() => latestToken = null;
    }
}
