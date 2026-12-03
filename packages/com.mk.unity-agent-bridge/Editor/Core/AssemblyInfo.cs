using System.Runtime.CompilerServices;

// Shared Editor viewport internals are not part of the package's user-facing API.
[assembly: InternalsVisibleTo("Mk.UnityAgentBridge.Editor.Features")]
[assembly: InternalsVisibleTo("Mk.UnityAgentBridge.Editor.Host")]
[assembly: InternalsVisibleTo("Mk.UnityAgentBridge.Editor.Adapters.UGUI")]

[assembly: InternalsVisibleTo("Mk.UnityAgentBridge.Editor.Tests.Core")]
[assembly: InternalsVisibleTo("Mk.UnityAgentBridge.Editor.Tests.Host")]
[assembly: InternalsVisibleTo("Mk.UnityAgentBridge.Editor.Features.Tests")]
[assembly: InternalsVisibleTo("Mk.UnityAgentBridge.Editor.Tests.UGUI")]
[assembly: InternalsVisibleTo("Mk.UnityAgentBridge.Editor.Tests.UGUI.EditorIntegration")]
