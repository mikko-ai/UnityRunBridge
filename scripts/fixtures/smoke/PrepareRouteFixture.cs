using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.EventSystems;
using UnityEngine.UI;
using UnityRunBridge.Smoke;

public static class PrepareRouteFixture
{
    public static void Setup()
    {
        PrepareGameView.Setup();
        var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
        AssetDatabase.CreateFolder("Assets", "Menu");
        var pane = new GameObject("Panel", typeof(RectTransform));
        var entry = Panel("Entry", pane.transform, 0, new Color(.15f, .5f, .75f), "Continue");
        entry.AddComponent<Button>();
        var prefab = PrefabUtility.SaveAsPrefabAsset(pane, "Assets/Menu/Panel.prefab");
        Object.DestroyImmediate(pane);

        new GameObject("EventSystem", typeof(EventSystem), typeof(StandaloneInputModule));
        var camera = new GameObject("Camera", typeof(Camera)).GetComponent<Camera>();
        camera.clearFlags = CameraClearFlags.SolidColor;
        camera.backgroundColor = new Color(.10f, .13f, .18f);
        var canvas = new GameObject("RouteCanvas", typeof(RectTransform), typeof(Canvas), typeof(GraphicRaycaster));
        canvas.GetComponent<Canvas>().renderMode = RenderMode.ScreenSpaceOverlay;
        var instance = (GameObject)PrefabUtility.InstantiatePrefab(prefab, canvas.transform);
        var fixture = new GameObject("RouteFixture").AddComponent<RouteFixture>();
        fixture.entry = instance.transform.GetChild(0).GetComponent<Button>();
        fixture.firstPanel = Panel("First", canvas.transform, 96, Color.gray, "First visit");
        fixture.repeatPanel = Panel("Repeat", canvas.transform, 96, Color.gray, "Welcome back");
        fixture.lockedPanel = Panel("Locked", canvas.transform, -82, Color.gray, "Level 10 required");
        fixture.closedPanel = Panel("Closed", canvas.transform, -82, Color.gray, "Event closed");
        fixture.resultPanel = Panel("Result", canvas.transform, 92, new Color(.1f, .44f, .28f), "Confirmed");
        fixture.cover = Panel("UnrelatedCover", canvas.transform, 0, Color.red, "Unrelated overlay");
        fixture.ready = new GameObject("Ready");
        fixture.ready.transform.SetParent(canvas.transform);
        if (!EditorSceneManager.SaveScene(scene, "Assets/Scenes/Routes.unity"))
            throw new System.InvalidOperationException("Could not save route fixture");
    }

    private static GameObject Panel(string name, Transform parent, int y, Color color, string caption)
    {
        var go = new GameObject(name, typeof(RectTransform), typeof(Image));
        var rect = go.GetComponent<RectTransform>();
        rect.SetParent(parent, false);
        rect.anchoredPosition = new Vector2(0, y);
        rect.sizeDelta = new Vector2(230, 50);
        go.GetComponent<Image>().color = color;
        var label = new GameObject("Label", typeof(RectTransform), typeof(Text));
        label.transform.SetParent(go.transform, false);
        var child = label.GetComponent<RectTransform>();
        child.anchorMin = Vector2.zero;
        child.anchorMax = Vector2.one;
        child.offsetMin = child.offsetMax = Vector2.zero;
        var text = label.GetComponent<Text>();
        text.font = Resources.GetBuiltinResource<Font>("LegacyRuntime.ttf");
        text.fontSize = 19;
        text.alignment = TextAnchor.MiddleCenter;
        text.text = caption;
        text.raycastTarget = false;
        return go;
    }
}
