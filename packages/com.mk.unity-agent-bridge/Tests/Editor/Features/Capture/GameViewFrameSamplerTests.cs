using System;
using System.Diagnostics;
using Mk.UnityAgentBridge.Editor.Capture;
using NUnit.Framework;
using Unity.Collections;
using UnityEngine;
using UnityEngine.LowLevel;
using UnityEngine.PlayerLoop;
using UnityEngine.Rendering;

namespace Mk.UnityAgentBridge.Editor.Tests.Capture
{
    public sealed class GameViewFrameSamplerTests
    {
        private sealed class ExistingCallback { }
        private sealed class ModifiedByAnotherPackage { }
        private static readonly Type End = typeof(PostLateUpdate.TriggerEndOfFrameCallbacks);

        private static PlayerLoopSystem Node(Type type) => new PlayerLoopSystem { type = type };

        private static PlayerLoopSystem Loop(params PlayerLoopSystem[] afterUpdate) =>
            new PlayerLoopSystem
            {
                subSystemList = new[] { new PlayerLoopSystem { type = typeof(PostLateUpdate), subSystemList = afterUpdate } }
            };

        [Test]
        public void InstallsAfterEndOfFrame_AndUninstallsWithoutDiscardingThirdPartyCallbacks()
        {
            var loop = Loop(Node(End), Node(typeof(ExistingCallback)));
            Assert.That(GameViewFrameSampler.InstallRenderHook(ref loop), Is.True);
            var children = loop.subSystemList[0].subSystemList;
            Assert.That(children.Length, Is.EqualTo(3));
            Assert.That(children[0].type, Is.EqualTo(End));
            Assert.That(children[1].updateDelegate, Is.Not.Null);
            Assert.That(children[2].type, Is.EqualTo(typeof(ExistingCallback)));
            Assert.That(GameViewFrameSampler.InstallRenderHook(ref loop), Is.False);

            loop.subSystemList[0].subSystemList = new[] { children[0], children[1], children[2], Node(typeof(ModifiedByAnotherPackage)) };
            Assert.That(GameViewFrameSampler.RemoveRenderHook(ref loop), Is.True);
            Assert.That(Array.ConvertAll(loop.subSystemList[0].subSystemList, n => n.type),
                Is.EqualTo(new[] { End, typeof(ExistingCallback), typeof(ModifiedByAnotherPackage) }));
            Assert.That(GameViewFrameSampler.RemoveRenderHook(ref loop), Is.False);
        }

        [Test]
        public void RefusesMissingOrAmbiguousRenderHook_InsteadOfFallingBackToEditorTick()
        {
            var without = Loop(Node(typeof(ExistingCallback)));
            var duplicated = Loop(Node(End), Node(typeof(ExistingCallback)), Node(End));
            Assert.That(GameViewFrameSampler.InstallRenderHook(ref without), Is.False);
            Assert.That(GameViewFrameSampler.InstallRenderHook(ref duplicated), Is.False);
            Assert.That(without.subSystemList[0].subSystemList.Length, Is.EqualTo(1));
            Assert.That(duplicated.subSystemList[0].subSystemList.Length, Is.EqualTo(3));
        }

        [TestCase(8L, 41L, 40L, 10, true)]
        [TestCase(7L, 41L, 40L, 10, false)]
        [TestCase(8L, 40L, 40L, 10, false)]
        [TestCase(8L, 39L, 40L, 10, false)]
        [TestCase(8L, 41L, 40L, -1, false)]
        [TestCase(8L, 41L, 40L, 250, true)]
        [TestCase(8L, 41L, 40L, 251, false)]
        public void ReadbackMustBelongToTheCurrentEpochAndBeNewerAndFresh(long generation, long id,
            long lastId, int ageMs, bool publish)
        {
            long now = Stopwatch.Frequency;
            long captured = now - ageMs * Stopwatch.Frequency / 1000;
            Assert.That(GameViewFrameSampler.CanPublish(8, generation, lastId, id, captured, now), Is.EqualTo(publish));
        }

        [Test]
        public void ReadbackRowsPreserveChannelsAndNormalizeOnlyBottomOrigin()
        {
            var raw = new byte[] { 255, 0, 0, 255, 0, 0, 255, 127, 0, 255, 0, 255, 0, 0, 0, 0 };
            using (var pixels = new NativeArray<byte>(raw, Allocator.Temp))
            {
                Assert.That(GameViewFrameSampler.CopyTopLeftRgba(pixels, 2, 2, true), Is.EqualTo(raw));
                Assert.That(GameViewFrameSampler.CopyTopLeftRgba(pixels, 2, 2, false),
                    Is.EqualTo(new byte[] { 0, 255, 0, 255, 0, 0, 0, 0, 255, 0, 0, 255, 0, 0, 255, 127 }));
            }
        }

        [Test]
        public void NativeGpuReadbackMatchesExistingGameViewPixelOrientation()
        {
            if (SystemInfo.graphicsDeviceType == GraphicsDeviceType.Null || !SystemInfo.supportsAsyncGPUReadback)
                Assert.Ignore("Requires a graphics device supporting async GPU readback.");

            var texture = new Texture2D(4, 4, TextureFormat.RGBA32, false);
            var gameSurface = RenderTexture.GetTemporary(8, 8, 0, RenderTextureFormat.ARGB32);
            var scaledSurface = RenderTexture.GetTemporary(4, 4, 0, RenderTextureFormat.ARGB32);
            var active = RenderTexture.active;
            Texture2D legacy = null;
            try
            {
                var colors = new Color32[16];
                for (int y = 0; y < 4; y++)
                for (int x = 0; x < 4; x++)
                    colors[y * 4 + x] = y >= 2 ? (x < 2 ? Color.red : Color.green) : (x < 2 ? Color.blue : Color.white);
                texture.SetPixels32(colors);
                texture.filterMode = FilterMode.Point;
                texture.Apply(false);
                Graphics.Blit(texture, gameSurface);
                gameSurface.filterMode = FilterMode.Point;
                legacy = CaptureController.ReadGameSurface(gameSurface, SystemInfo.graphicsUVStartsAtTop);
                Graphics.Blit(gameSurface, scaledSurface);
                var request = AsyncGPUReadback.Request(scaledSurface, 0, TextureFormat.RGBA32);

                // A synchronous wait is acceptable only inside this isolated EditMode test.
                request.WaitForCompletion();
                Assert.That(request.hasError, Is.False);
                var readback = request.GetData<byte>();
                Assert.That(readback.Length, Is.EqualTo(4 * 4 * 4));
                var rgba = GameViewFrameSampler.CopyTopLeftRgba(readback, 4, 4, SystemInfo.graphicsUVStartsAtTop);
                for (int y = 0; y < 4; y++)
                for (int x = 0; x < 4; x++)
                {
                    Color32 expected = legacy.GetPixel(x * 2 + 1, legacy.height - 2 - y * 2);
                    var i = 4 * (y * 4 + x);
                    Assert.That(new Color32(rgba[i], rgba[i + 1], rgba[i + 2], rgba[i + 3]),
                        Is.EqualTo(expected), $"x={x}, y={y}");
                }
            }
            finally
            {
                RenderTexture.active = active;
                if (legacy != null) UnityEngine.Object.DestroyImmediate(legacy);
                UnityEngine.Object.DestroyImmediate(texture);
                RenderTexture.ReleaseTemporary(scaledSurface);
                RenderTexture.ReleaseTemporary(gameSurface);
            }
        }

        [Test]
        public void EditModeDoesNotMakeAFrameStreamAvailable()
        {
            Assert.That(GameViewFrameSampler.Start(384, 20), Is.EqualTo("capture_unavailable"));
            Assert.That(GameViewFrameSampler.Latest, Is.Null);
        }
    }
}
