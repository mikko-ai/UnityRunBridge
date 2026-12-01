using System;
using UnityEngine;
using UnityEngine.UI;

namespace UnityRunBridge.Smoke
{
    // Synthetic state and UI are independent: injection changes only the display unless stated otherwise.
    public sealed class RouteFixture : MonoBehaviour
    {
        public Button entry;
        public GameObject closedPanel, lockedPanel, firstPanel, repeatPanel, resultPanel, cover, ready;
        private static RouteFixture current;
        private bool windowOpen, repeat, suppress;
        private int level, callbacks;
        private float unlockAt;

        private void Awake()
        {
            Application.runInBackground = true;
            current = this;
            entry.onClick.AddListener(() =>
            {
                callbacks++;
                if (!suppress)
                    resultPanel.SetActive(true);
            });
            Setup("open");
        }

        public static bool WindowOpen() => current.windowOpen;
        public static int Level() => current.level;
        public static string Visit() => current.repeat ? "repeat" : "first";
        public static int BrokenRead() => throw new InvalidOperationException("fixture probe failure");
        public static int SlowRead()
        {
            System.Threading.Thread.Sleep(250); // fixture only: prove responses already older than maxAgeMs are rejected
            return current.level;
        }

        private void Update()
        {
            if (unlockAt > 0 && Time.realtimeSinceStartup >= unlockAt)
            {
                unlockAt = 0;
                entry.interactable = true;
                ready.SetActive(true);
            }
        }

        public static int Setup(string state)
        {
            var value = current;
            if (state == "advance-clock")
            {
                value.windowOpen = false;
                value.ready.SetActive(true);
                return value.callbacks;
            }
            if (state == "count")
                return value.callbacks;

            value.callbacks = 0;
            value.unlockAt = 0;
            value.windowOpen = state != "closed";
            value.level = state == "locked" ? 9 : 10;
            value.repeat = state == "repeat";
            value.suppress = state == "missing-popup";
            value.entry.interactable = state != "disabled" && state != "closed" && state != "locked";
            value.closedPanel.SetActive(state == "closed");
            value.lockedPanel.SetActive(state == "locked");
            value.firstPanel.SetActive(!value.repeat);
            value.repeatPanel.SetActive(value.repeat);
            value.cover.SetActive(state == "covered");
            value.ready.SetActive(state != "gate");
            value.resultPanel.SetActive(false);
            if (state == "delayed-open")
            {
                value.ready.SetActive(false);
                value.entry.interactable = false;
                value.unlockAt = Time.realtimeSinceStartup + .5f;
            }
            return value.callbacks;
        }
    }
}
