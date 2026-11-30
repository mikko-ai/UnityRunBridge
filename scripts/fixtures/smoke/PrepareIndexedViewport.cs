using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.EventSystems;
using UnityEngine.UI;

public static class PrepareIndexedViewport
{
    public static void Setup()
    {
        PrepareGameView.Setup();
        var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
        new GameObject("EventSystem", typeof(EventSystem), typeof(StandaloneInputModule));
        var camera = new GameObject("Camera", typeof(Camera)).GetComponent<Camera>();
        camera.clearFlags = CameraClearFlags.SolidColor;
        camera.orthographic = true;
        var canvas = new GameObject("Canvas", typeof(RectTransform), typeof(Canvas), typeof(GraphicRaycaster));
        canvas.GetComponent<Canvas>().renderMode = RenderMode.ScreenSpaceCamera;
        canvas.GetComponent<Canvas>().worldCamera = camera;
        var probe = new GameObject("ViewportProbe").AddComponent<IndexedViewportProbe>();
        probe.target = AddButton("Target", canvas.transform, new Vector2(.7f, .91f));
        probe.offscreen = AddButton("Offscreen", canvas.transform, new Vector2(.7f, 1.10f));
        probe.cover = AddGraphic("Cover", canvas.transform, new Vector2(.7f, .91f)).gameObject;
        probe.cover.SetActive(false);
        if (!EditorSceneManager.SaveScene(scene, "Assets/Scenes/Viewport.unity"))
            throw new System.InvalidOperationException("Could not save indexed viewport fixture");
    }

    private static Button AddButton(string name, Transform parent, Vector2 anchor)
    {
        RectTransform rect = AddRect(name, parent, anchor, new Vector2(110, 80));
        var button = rect.gameObject.AddComponent<Button>();
        var art = AddGraphic("Art", rect, new Vector2(.5f, .5f));
        button.targetGraphic = art;
        return button;
    }

    private static Image AddGraphic(string name, Transform parent, Vector2 anchor)
    {
        return AddRect(name, parent, anchor, new Vector2(110, 80)).gameObject.AddComponent<Image>();
    }

    private static RectTransform AddRect(string name, Transform parent, Vector2 anchor, Vector2 size)
    {
        var rect = new GameObject(name, typeof(RectTransform)).GetComponent<RectTransform>();
        rect.SetParent(parent, false);
        rect.anchorMin = rect.anchorMax = anchor;
        rect.anchoredPosition = Vector2.zero;
        rect.sizeDelta = size;
        return rect;
    }
}
