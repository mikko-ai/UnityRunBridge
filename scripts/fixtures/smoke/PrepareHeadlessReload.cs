using System;
using System.IO;
using UnityEditor;
using UnityEngine;

// Runs only in the disposable Edit Mode package-doctor fixture.
[InitializeOnLoad]
internal static class PrepareHeadlessReload
{
    private const string Request = "package-reload.request";
    private const string Before = "package-reload-before.txt";
    private const string After = "package-reload-after.txt";
    private static readonly string Domain = Guid.NewGuid().ToString("N");
    private static bool requested;

    static PrepareHeadlessReload()
    {
        if (!Application.isBatchMode) return;
        if (File.Exists(Before))
        {
            WriteMarker(After);
            return;
        }
        AssemblyReloadEvents.beforeAssemblyReload += () => {
            if (requested) WriteMarker(Before);
        };
        EditorApplication.update += Poll;
        WriteMarker("package-reload-ready.txt");
    }

    private static void Poll()
    {
        if (requested || !File.Exists(Request) || EditorApplication.isPlayingOrWillChangePlaymode ||
            EditorApplication.isCompiling || EditorApplication.isUpdating) return;
        File.Delete(Request);
        requested = true;
        EditorUtility.RequestScriptReload();
    }

    private static void WriteMarker(string path)
    {
        File.WriteAllText(path + ".tmp", Domain);
        File.Move(path + ".tmp", path);
    }
}
