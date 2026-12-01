using Mk.UnityAgentBridge.Editor.Json;
using Mk.UnityAgentBridge.Editor.Routing;
using NUnit.Framework;
using UnityEditor.PackageManager;
using System.Linq;

namespace Mk.UnityAgentBridge.Editor.Tests.Routing
{
    public sealed class CapabilitiesControllerTests
    {
        private static bool HasUguiCapabilities()
        {
            foreach (string capability in CapabilityRegistry.All())
            {
                if (capability == "interaction")
                {
                    return true;
                }
            }

            return false;
        }

        [Test]
        public void BuildResponse_IncludesBridgeVersionAndCoreCapability()
        {
            JsonValue response = CapabilitiesController.BuildResponse();

            Assert.IsTrue(response["ok"].AsBoolean);
            Assert.AreEqual(BridgeConfig.Version, response["bridgeVersion"].AsString);

            bool hasCore = false;
            foreach (JsonValue capability in response["capabilities"].Items)
            {
                if (capability.AsString == "core")
                {
                    hasCore = true;
                }
            }

            Assert.IsTrue(hasCore);
        }

        [Test]
        public void BuildResponse_ListsRegisteredRoutes()
        {
            JsonValue response = CapabilitiesController.BuildResponse();
            bool playerPointer = UnityEditor.Compilation.CompilationPipeline.GetAssemblies()
                .Any(assembly => assembly.name == "Mk.UnityAgentBridge.Editor.Adapters.InputSystem");
            int optionalRoutes = playerPointer ? 3 : 0;
            int optionalCapabilities = playerPointer ? 1 : 0;
            if (HasUguiCapabilities())
            {
                Assert.AreEqual(39 + optionalRoutes, response["routes"].Count);
                Assert.AreEqual(10 + optionalCapabilities, response["capabilities"].Count);
            }
            else
            {
                Assert.AreEqual(26 + optionalRoutes, response["routes"].Count);
                Assert.AreEqual(7 + optionalCapabilities, response["capabilities"].Count);
            }
            Assert.AreEqual(playerPointer,
                response["capabilities"].Items.Any(value => value.AsString == "game-view-gesture"));
        }

        [Test]
        public void BridgeVersion_MatchesPackageJsonVersion()
        {
            PackageInfo packageInfo = PackageInfo.FindForAssembly(typeof(BridgeConfig).Assembly);
            Assert.IsNotNull(packageInfo, "无法通过 PackageInfo 找到本包，检查测试工程的包依赖是否为 file: 引用");
            Assert.AreEqual(packageInfo.version, BridgeConfig.Version);
        }
    }
}
