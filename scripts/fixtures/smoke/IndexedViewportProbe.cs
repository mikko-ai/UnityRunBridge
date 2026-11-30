using UnityEngine;
using UnityEngine.UI;

public sealed class IndexedViewportProbe : MonoBehaviour
{
    public Button target;
    public Button offscreen;
    public GameObject cover;
    private int callbacks;

    private void Start()
    {
        target.onClick.AddListener(() => callbacks++);
        offscreen.onClick.AddListener(() => callbacks++);
    }

    public static string Control(string action)
    {
        var probe = FindObjectOfType<IndexedViewportProbe>();
        if (action == "cover") probe.cover.SetActive(true);
        if (action == "wrong-handler")
        {
            probe.cover.SetActive(false);
            probe.target.targetGraphic.gameObject.AddComponent<Button>().onClick.AddListener(() => probe.callbacks++);
        }
        // Record the Screen dimensions as seen by the Bridge's Editor thread, not by a player callback.
        return $"{probe.callbacks}:{Screen.width}x{Screen.height}";
    }
}
