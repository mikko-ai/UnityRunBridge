# UnityRunBridge

UnityRunBridge 提供一个轻量级的 Editor-only Unity 包和一个 Python CLI，用于通过脚本或 Agent 控制本地 Unity Editor 实例。

当前功能范围：

- 启动 Unity Editor 进程。
- 通过本地 HTTP 桥接查询 Editor 状态（含编译状态、Play Mode 状态）。
- 进入、停止、暂停和恢复 Play Mode，命令会等待 Unity 真正收敛到目标状态才返回。
- 打开 Unity 项目中的场景。
- 触发脚本重编译并等待结果（`unityctl refresh`）。
- 诊断本机环境与 Bridge 连通性（`unityctl doctor`）。
- 只读查询场景 Hierarchy 结构（`unityctl hierarchy`）与 Play Mode 截图（`unityctl snapshot`）。
- 在安装 UGUI 时支持按节点或 Game View 截图坐标点击，以及输入 / 设值（`click` / `click-at` / `input` / `set-value`）。
- 可选 [Midscene Game View 示例](examples/midscene-game-view/README.md)：从 Play Mode 截图定位、点击 UGUI 并做视觉断言，不引入第二套 Bridge。
- 零侵入调用游戏侧暴露的命令（`unityctl gameplay`，默认关闭）。
- 录制 UGUI 语义动作为 `actions.jsonl`（`unityctl record`，需 UGUI），供复盘或生成 scenario 草稿。
- 用 JSON 文件固化「操作 → 断言」的自动化验证脚本并可重复执行（`unityctl scenario`）。
- `ProfilerRecorder` 逐帧性能采样，用于改动前后的相对回归比较（`unityctl profile`）。
- 独立进程执行 Player 构建并生成结构化报告（`unityctl build`）。
- 项目健康检查：编译、缺失脚本引用、构建场景列表、包一致性与离线资源检查（`unityctl health`）。

Bridge 在 Unity Editor 内监听 `127.0.0.1` 上的某个端口（默认从 `17890` 开始，被占用会自动顺延），实际端口和鉴权 token 由 Unity 写入项目内的 `.unity-agent/bridge.json` 握手文件，CLI 会自动读取，不需要手动配置。

[Unity 2022.3 回归验收](docs/unity-2022-smoke.md)：可复跑 UTF、横竖屏截图与坐标点击，并提取失败证据。

## 环境要求

- Unity Editor `2022.3` 或更高版本。
- Python `3.11` 或更高版本。
- `uv` 用于 Python 依赖管理和命令执行。

## 添加 Unity 包

将包添加到 Unity 项目的 `Packages/manifest.json` 中。推荐直接使用 `unityctl init`：它会检测 manifest 是否已包含 bridge 包依赖，缺失时询问是否写入（详见下文「初始化 Unity Project」）。也可以按以下方式手动添加。

### 正式引用（推荐）

通过 GitHub 远端地址引用已发布的 UPM 包：

```json
{
  "dependencies": {
    "com.mk.unity-agent-bridge": "https://github.com/mikko-ai/UnityRunBridge.git#upm/vX.Y.Z"
  }
}
```

将 `upm/vX.Y.Z` 替换为需要的版本 tag（例如 `upm/v0.1.0`）。该包仅在 Editor 下运行，并在 Unity Editor 加载时启动本地桥接服务。

### 本地开发

在本仓库内开发包时，可使用 `file:` 引用：

```json
{
  "dependencies": {
    "com.mk.unity-agent-bridge": "file:/absolute/path/to/UnityRunBridge/packages/com.mk.unity-agent-bridge"
  }
}
```

请使用本仓库在你机器上的绝对路径。

### 可选依赖与 Capability 差异（0.3.0+）

`com.mk.unity-agent-bridge` **不再**在 `package.json` 中强依赖 `com.unity.ugui` / TMP / Input System。需要的包由**项目** `Packages/manifest.json` 自行声明；缺包时对应 Adapter 程序集不参与编译，Bridge 仍可启动，但部分 capability 不会声明。

| 安装组合 | 典型可选依赖 | 路由 / capability | 说明 |
|----------|--------------|-------------------|------|
| Core-only（NoUGUI） | 无 | **25 / 7** | 无 `interaction`、`recording`；`hierarchy`/`capture`/`profiling`/`health` 等仍可用 |
| UGUI + Legacy Input | `com.unity.ugui` | **34 / 9** | 含 `interaction`、`recording`；指针走 Legacy Input Manager |
| UGUI + Input System | `ugui` + `com.unity.inputsystem` | **34 / 9** | Player Settings 中 Active Input Handling 设为 Input System Package 或 Both |
| UGUI + Both | 同上 + Legacy 仍启用 | **34 / 9** | 两套指针后端并存时 Input System 优先（Priority 更高） |
| UGUI + TMP | `ugui` + `com.unity.textmeshpro` | **34 / 9** | TMP 文本 / `TMP_InputField` / `TMP_Dropdown` 富化；需导入 TMP Essential Resources |
| Full | `ugui` + TMP + Input System | **34 / 9** | 仓库测试矩阵的完整组合 |

- 缺 UGUI 时执行 `click` / `input` / `set-value` / `record`，CLI 返回 `bridge_capability_missing`（不是笼统 404）。
- 示例 manifest：[`examples/unity-project-manifest/`](examples/unity-project-manifest/)（`core-only.json`、`ugui-legacy.json`、`ugui-inputsystem.json`、`ugui-tmp.json`、`full.json`）。
- 包内破坏性变化仅限**内部程序集拆分**；对外 HTTP 路径、信封与错误码保持兼容。详见包内 [`CHANGELOG.md`](packages/com.mk.unity-agent-bridge/CHANGELOG.md)。

## 安装 CLI

### 从 GitHub Release 安装（正式）

在 [GitHub Releases](https://github.com/mikko-ai/UnityRunBridge/releases) 页面找到对应版本，使用 wheel 安装：

```bash
uv tool install --force https://github.com/mikko-ai/UnityRunBridge/releases/download/vX.Y.Z/unity_run_bridge-X.Y.Z-py3-none-any.whl
```

将 `vX.Y.Z` 和 wheel 文件名替换为实际版本。安装后验证：

```bash
unityctl --version
```

### 本地开发安装

本地开发安装：

```bash
cd /absolute/path/to/UnityRunBridge
uv tool install --editable ./src/unityctl
```

安装后可以在任意目录运行：

```bash
unityctl --help
```

开发调试 CLI 时，也可以继续在 `src/unityctl` 下使用低层开发命令：

```bash
cd src/unityctl
uv run unityctl --help
```

## 命令参考

所有命令以 JSON 输出。全局选项 `--project PATH` 可指定 Unity 项目根目录（默认从当前目录向上查找）。

| 命令 | 说明 |
| --- | --- |
| `init` | 初始化 `.unity-agent` 配置目录 |
| `plugins init midscene` | 在任意目录初始化用户级 Midscene 配置模板，不覆盖已有配置 |
| `config show` | 输出合并后的有效配置 |
| `config validate` | 校验 `config.json` 与 `config.local.json` |
| `config set-local KEY VALUE` | 更新本机配置字段 |
| `start` | 启动 Unity Editor（默认等待 Bridge 握手） |
| `status` | 查询 Editor 状态（编译、Play Mode、当前场景等） |
| `play` | 进入 Play Mode（可选 `--session` 记录运行日志） |
| `stop` | 退出 Play Mode（可选 `--latest` 生成 summary） |
| `pause` / `resume` | 暂停 / 恢复 Play Mode |
| `open-scene PATH` | 在 Editor 中打开场景 |
| `refresh` | 触发脚本重编译并等待完成 |
| `logs` / `errors` / `summary` | 读取 session 日志、错误与 summary |
| `ui-index` | 增量同步、离线查找、用途注释、运行态来源绑定与安全点击（Unity 2022.3 UGUI） |
| `doctor` | 只读诊断项目配置、CLI/UPM/运行态版本与 Bridge 连通性；可核验任务所需能力 |
| `hierarchy roots/tree/find/ancestors/inspect` | 只读查询场景 Hierarchy 结构 |
| `snapshot` | Play Mode 截图（落盘 PNG） |
| `click-at` | 按截图像素点击最上层 UGUI 命中点；Game View 尺寸变化时拒绝执行 |
| `click` / `input` / `set-value` | 模拟 UGUI 点击 / 输入 / 设值（需 Play Mode，且项目已安装 UGUI） |
| `gameplay list` / `gameplay invoke` | 零侵入调用游戏侧暴露的命令（默认关闭） |
| `record start` / `record status` / `record stop` | 录制 UGUI 语义动作到 `actions.jsonl`（需 UGUI） |
| `profile start` / `profile status` / `profile stop` | `ProfilerRecorder` 逐帧性能采样 |
| `scenario validate` / `scenario run` / `scenario from-recording` | 可复跑的自动化验证脚本引擎 |
| [`runs list` / `runs show`](docs/unityctl-runs.md) | 在同一入口查看 Agent、Scenario、UTF、Midscene 的失败、截图和日志 |
| [`watch` / `agent-run`](docs/unityctl-watch.md) | 本地中文监看：跟随 Scenario 或 Agent 的实际操作，查看理由、命令、截图、点击落点和断言 |
| [`test run` / `test status`](docs/unityctl-utf.md) | 在独立 Unity 进程运行 UTF EditMode / PlayMode，查询结构化结果 |
| `build` | 独立进程执行 Player 构建并生成 `build-report.json` |
| `build-size` | 离线分析构建大小、交付预算和资源导入线索 |
| `health` | 项目健康检查（编译/缺失脚本/构建场景/包一致性） |
| `skills init` / `skills update` | 安装 / 更新内置 agent skills（unityctl 参考手册 + project skill creator） |

查看完整参数说明：

```bash
unityctl --help
unityctl play --help
unityctl config --help
```

## 初始化 Unity Project

在 Unity 项目根目录执行。Unity 项目根目录指包含 `Assets`、`Packages` 和 `ProjectSettings` 的目录：

```bash
cd /absolute/path/to/UnityProject
unityctl init
```

`init` 会展示检测到的 Unity project root，并要求确认后才写入文件。脚本或 CI 中可以使用 `unityctl init --yes`。

`unityctl init` 会创建：

```text
.unity-agent/config.json
.unity-agent/config.local.json
.unity-agent/schemas/*.json
.unity-agent/.gitignore
```

如果已经初始化，默认的 `init` 只补缺失文件，不会覆盖已有的 `config.json` / `config.local.json`（内置 schema 文件除外，它们总是被刷新）。**只有要重置这两个配置时才使用 `--force`，该选项会覆盖已有内容。**`config.json` 保存可提交的项目配置，例如 Unity 版本、Bridge 期望端口和超时时间。`config.local.json` 保存本机配置，例如 Unity 可执行文件路径，由 `.unity-agent/.gitignore` 忽略（`init` 会维护该文件，缺失才补）。

`init` 还会检测 `Packages/manifest.json` 是否已包含 `com.mk.unity-agent-bridge` 依赖：

- 已存在：保持不动，输出 `"packageAction": "already_installed"`。
- 缺失且在交互终端中：询问是否写入，同意后写入依赖（默认引用与 CLI 版本一致的 `upm/vX.Y.Z` tag）。
- 缺失且非交互（含 `--yes`）：默认不修改 manifest，仅在 `nextSteps` 中提示。

相关参数：

```bash
unityctl init --install-package                 # 缺失时直接写入，不询问（适合脚本/CI，可与 --yes 组合）
unityctl init --no-install-package              # 跳过 manifest 检测与写入
unityctl init --install-package --package-ref "file:/absolute/path/to/pkg.tgz"  # 自定义依赖引用
```

配置文件是纯 JSON，不支持注释；字段说明见 `.unity-agent/schemas/config.schema.json` 和 `config.local.schema.json`。

校验配置：

```bash
unityctl config validate
```

查看有效配置：

```bash
unityctl config show
```

更新本机 Unity 路径：

```bash
unityctl config set-local unityExecutablePath "/Applications/Unity/Hub/Editor/2022.3.62f2/Unity.app/Contents/MacOS/Unity"
```

## 启动 Unity

```bash
unityctl start
```

默认会等待 Unity Editor 完成握手（写出 `bridge.json` 并可被连接）。若项目已在运行且 Bridge 可达，重复执行会直接返回 `already_running`，不会重复启动 Unity 进程。需要只启动 Unity 进程时：

```bash
unityctl start --no-wait
```

启动成功后，Unity 日志中会出现类似：

```text
Unity Agent Bridge listening on http://127.0.0.1:17890/
```

## 控制 Editor

在 Unity 项目根目录或其子目录执行：

```bash
unityctl status
unityctl play
unityctl pause
unityctl resume
unityctl stop
unityctl open-scene "Assets/Scenes/Login.unity"
unityctl refresh
unityctl doctor
```

所有命令均输出 JSON。成功响应中包含 `"ok": true`。`play`/`stop`/`refresh` 会轮询 Unity 状态直到收敛（进入/退出 Play Mode、编译完成），可以用 `--timeout` 覆盖配置中的默认超时，用 `--no-wait`（`refresh` 除外）跳过等待。

### 旧工程升级诊断

首次接手、切换工程或更新工具后，先运行 `unityctl doctor`。报告的 `versions` 包含 CLI 版本、已安装 Skill 的版本标记、工程配置格式与 CLI 预期格式、`Packages/manifest.json` 中的 Bridge 引用和可识别的声明版本，以及 Editor 实际加载的 Bridge 版本。配置的 `version: 1` 是格式版本，不是 CLI 或 UPM 版本。缺失的版本显示为 `null`；分支、提交和本地路径不猜版本。版本不同写入 `warnings`，本身不会导致检查失败。

默认检查工程内的 `.agents/skills/unityctl/SKILL.md`；如果 Skill 安装到了别处，用 `unityctl doctor --skills-target <Skill 根目录>`。报告的 `skillPath` 是此次检查的文件，不代表自动识别了 Agent 加载的 Skill。

如果任务依赖特定能力，可重复指定 `--require-capability NAME` 和 `--require-route METHOD PATH`，例如：

```bash
unityctl doctor --require-capability interaction --require-route POST interaction/click-at
```

检查只读取 Bridge 的能力清单，不会执行点击或修改工程。明确缺少能力时，按 `repairGuidance` 先排查可选依赖，再决定是否升级 Bridge；缺乏元数据时标为未核验，不据此修改工程。需修改依赖的步骤标记为 `requiresApproval: true`；确认后才更换依赖，重新加载并按输出的命令复查。

## Session-based 运行观测

运行带 session 的 Play Mode：

```bash
unityctl play \
  --session login-flow \
  --scene Assets/Scenes/Login.unity \
  --task "verify login flow"
```

CLI 会在 Unity 项目下创建：

```text
<ProjectRoot>/.unity-agent/sessions/<sessionId>/
  session.json
  unity-console.jsonl
```

停止并生成 `summary.json`：

```bash
unityctl stop --latest
```

如果收敛过程中出现编译失败、超时或 Unity Editor 意外退出，`session.json` 的 `status` 会被标记为 `failed` 并记录 `failedReason`，同时仍然会生成对应的 `summary.json`。

查看日志和 summary：

```bash
unityctl logs --latest --limit 100
unityctl errors --latest
unityctl summary --latest
```

日志量大时，`logs` 支持在查询侧过滤（完整日志始终保留在 `unity-console.jsonl` 中）：

```bash
unityctl logs --latest --grep "关键字"             # 按 message 子串过滤（不区分大小写）
unityctl logs --latest --type Error,Exception     # 按日志类型过滤
unityctl logs --latest --after-sequence 500       # 只看 sequence > 500 的增量日志
```

`logs` 与 `errors` 输出的每条日志都带 `line` 字段（该条日志在 `unity-console.jsonl` 中的 1-based 行号），需要查看某条日志前后的上下文时，可以据此直接定位到完整日志文件。

也可以显式指定 session 目录：

```bash
unityctl summary --session-path "/absolute/path/to/UnityProject/.unity-agent/sessions/2026-07-02_100000_login-flow"
```

可选 log rules（保存到 Unity 项目的 `.unity-agent/log-rules.json`）：

```json
{
  "ignore": [
    {
      "type": "Error",
      "messageContains": "Expected test error"
    }
  ],
  "watch": [
    {
      "messageContains": "本次要验证的关键日志片段"
    }
  ]
}
```

两类规则的匹配字段都是 `type` 和 `messageContains`（同时给出时须同时满足）：

- `ignore`（降噪）：命中的 Error/Exception/Assert 日志不再计入问题统计。`errors` 命令与 `summary` 命令共用同一套分类逻辑，口径保持一致。
- `watch`（聚焦）：命中的日志在生成 summary 时被提取进 `watchedLogs` 字段（带 `line` 行号，最多保留最近 50 条，`watchedCount` 记录全量命中数），不影响问题分类。适合在 `play` 前声明本次运行的关注点，`stop --latest` 后直接从 summary 拿到命中日志。

## 查询 Hierarchy / 截图（只读，Play Mode 内外均可用于查询）

```bash
unityctl hierarchy roots                                # 列出所有已加载场景的根节点
unityctl hierarchy tree MainCanvas --depth 2            # 从指定节点向下遍历子树
unityctl hierarchy find --component Button --active-only
unityctl hierarchy inspect MainCanvas/ShopWindow/BuyButton
unityctl snapshot --reason assert_failure                # 需 Play Mode，截图落盘为 PNG
```

节点用 `path`（`/` 分隔）或 `instanceId` 定位；`snapshot` 受 `config.json` 里 `capture.screenshot` 配置管控（开关、配额、是否允许 agent 主动请求）。

## 模拟 UI 操作 / Gameplay 命令桥（需 Play Mode；UI 操作还需 UGUI）

```bash
unityctl click MainCanvas/ShopWindow/BuyButton           # 默认对目标做射线遮挡验证
unityctl input MainCanvas/Login/NameField --text "Alice" --submit
unityctl set-value MainCanvas/Settings/VolumeSlider --value 0.5

unityctl gameplay list                                   # 查看可调用命令菜单（需先在 config.json 开启 gameplay.enabled）
unityctl gameplay invoke CheatManager.AddGold --args '{"amount": 100}'
```

`click`/`input`/`set-value` 直接派发 Unity 事件系统事件链，不是修改内部状态；项目未安装 `com.unity.ugui` 时 Bridge 不声明 `interaction`，CLI 返回 `bridge_capability_missing`。`gameplay` 是零侵入调用游戏代码的通道（duck-typed attribute 或白名单），**默认关闭**，需在 `config.json` 显式开启且应只在测试/开发环境使用。

## 录制与自动化验证脚本（Scenario）

```bash
unityctl record start                                     # 录制手工点击/输入为 actions.jsonl
unityctl record stop

unityctl scenario from-recording actions.jsonl -o draft.json   # 从录制生成 scenario 草稿
unityctl scenario validate draft.json                     # 只做结构校验，不连接 Bridge
unityctl scenario run draft.json                          # 执行并生成 session + summary（含断言结果）
```

scenario 用 JSON 文件把「打开场景 → 操作 UI → 等待收敛 → 断言事实」固化成可重复执行、机器判定通过/失败的脚本；断言判定全部在 CLI 侧完成。字段结构见 `schemas/scenario.schema.json`。

[UI 回归示例](examples/verification/ui/README.md) 使用两种固定分辨率，验证弹窗打开与关闭的焦点变化，并强制保留尺寸正确的 PNG。布局裁切、对比度和实际手柄导航仍需人工验收。

### 按游戏状态运行 Scenario（0.7.x）

同一游戏界面随时间、等级或玩家进度变化时，可让工程声明受控事实和短 Scenario。使用 `unityctl doctor --scenario-routes` 核验 Bridge，`unityctl scenario preview-routes <规则>` 只读预览，`unityctl scenario run-routes <规则>` 仅在唯一匹配时执行。点击前复核，遇到未知、歧义、遮挡不降级点击。Watch 和历史记录不需要模型。

详见[工程规则、配置和示例](src/unityctl/unityctl/skill_assets/unityctl/references/scenario-routes.md)，也可按 [Agent 开发交接](docs/agent-handoff.md) 在合成工程复跑。

## 性能采样与 Build 诊断

```bash
unityctl profile start                                    # 需 Play Mode，ProfilerRecorder 逐帧采样
# 让游戏运行一段时间……
unityctl profile stop                                     # 返回 metricsPath 及 avg/max/p95 汇总

unityctl build --target StandaloneOSX                     # 独立 batchmode 进程执行 Player 构建
```

`profile` 的采样值含 Editor 自身开销，只适合同机同项目改动前后的相对回归比较。`build` 会在独立 Unity 进程里执行（与正在运行的交互式 Editor 互斥，不会自动关闭），产物落在 `.unity-agent/builds/<buildId>/`，含 `build-report.json` 与 `build.log`。

### Editor 性能回归

[性能回归示例](examples/verification/performance/README.md) 固定场景、预热和采样窗口，先取得三轮基线，再用 scenario 检查主线程与 GC 分配 p95。样本不足或中断不能通过预算。Editor 结果只用于同机相对比较。

### 构建体积诊断

```bash
unityctl build --target StandaloneOSX --clean
unityctl build-size --build-dir <本次构建归档路径> --report-budget-mib 200 --top 20
unityctl build-size --artifact MyGame.zip --artifact-budget-mib 100
unityctl build-size --scan-platform Android --max-texture-size 2048
```

`build-size` 不启动 Unity。日志未压缩统计、Unity 构建摘要和交付文件实测分别输出；预算缺证据时返回非零，不用旧构建或静态扫描代替。增量构建可能没有资源明细，配套更新 CLI 和 Unity 包后可用 `build --clean` 让 Unity 完整重建 Player 数据。静态扫描不是构建依赖分析，也不会修改导入设置。

## 项目健康检查

```bash
unityctl health                                            # 跑全部检查项
unityctl health --check compilation,missing_scripts        # 只跑指定项
unityctl health --check assets                             # 离线检查 .meta、GUID 与文本脚本引用
```

五项独立检查：`compilation`（编译）、`missing_scripts`（已加载场景 + 全部 Prefab 资产的缺失脚本引用）、`build_scenes`（构建场景列表）、`packages`（UPM 包一致性）、`assets`（离线资源检查）。`compilation`/`missing_scripts` 需要 Bridge，不可达时该项标记 `skipped` 而不计入整体失败。

以上各命令的完整参数、错误码和判读规则见内置的 [`unityctl` agent skill](src/unityctl/unityctl/skill_assets/unityctl/SKILL.md)（`unityctl skills init` 后也会安装到你的 Unity 项目里）。

## Agent Skill

CLI 内置了两份 agent skill（目录形态）：`unityctl`（参考手册，描述"改代码 → refresh → play → summary"的标准 Unity 验证流程）与 `unityctl-project-skill-creator`（引导为项目生成自定义 skill），供 Cursor、Claude Code 等 coding agent 学习使用。

在 Unity 项目根目录（或其子目录）安装：

```bash
unityctl skills init
```

默认安装到 Unity 项目的 `.agents/skills/` 下（每个 skill 一个目录）。可以用 `--target` 指定其他 skills 根目录，相对路径基于项目根目录解析，也支持绝对路径：

```bash
unityctl skills init --target .cursor/skills          # 安装到项目的 .cursor/skills/
unityctl skills init --target ~/.claude/skills        # 安装到全局目录（绝对路径不要求在 Unity 项目内执行）
```

行为语义与 `init` / schema 一致：

- `skills init`：目录已存在时不覆盖，返回 `already_installed`。
- `skills update`：与内置内容有差异时整目录覆盖刷新（未安装则直接安装，无差异返回 `up_to_date`）；升级 CLI 后运行一次即可同步 skill。

skill 的 frontmatter 中带有 `x-unityctl-version` 字段，记录生成它的 CLI 版本。

内置 Skill 的触发范围可用[中英双语触发评测](evals/README.md)检查。离线自检随 Python 测试运行；盲评可独立导出与评分。

使用 [UI 索引](docs/unityctl-ui-index.md)可增量同步 UGUI Prefab、离线查找候选控件，记录用途与证据，再对已核验实例做非强制点击。静态候选不等于运行态可点击。

## 让 Agent 逐步学会玩法

运行、截图与 Watch 回答「这次发生了什么」，玩法知识回答「下次该怎么做」。可以对 Agent 说：

- 「继续测试这个玩法，先查上次验证过的路线，把新卡点记下来。」
- 「上次还有哪些问题需要我回答？只查记录，不开 Unity。」
- 「Q-… 的正确流程是……先记为待复验。」

内置 Skill 优先使用工程已有知识库；无约定时，在允许写入的工程中使用 `.unity-agent/gameplay-knowledge/`。用户说明不等于实测，复验后才标为已验证。知识与内置 Skill 分开存放，不随 Skill 更新覆盖；不会自动上传、提交或修改游戏代码。详见[玩法经验工作流](src/unityctl/unityctl/skill_assets/unityctl/references/gameplay-learning.md)。

## 为你的项目编写自定义 skill

官方 `unityctl` skill 是通用参考手册，由 `unityctl skills update` 整目录覆盖刷新，**不要直接修改它**。可复用的玩法经验按上节保存在工程内；如果需要为团队约定专属操作流程，再编写自己的 Skill：

1. 在 `.agents/skills/<名字>/SKILL.md` 新建自己的 skill（`skills update` 永不触碰官方分发清单之外的目录）。
2. 自定义 skill 里写项目知识（界面约定、专属验证流程），组合调用 unityctl 命令即可；不要复述命令用法，用法以官方 skill 为准，避免两处过时。
3. 现成的数据扩展点：`scenario` JSON（可复跑验证脚本）、`.unity-agent/log-rules.json`（ignore 降噪 / watch 聚焦）、`gameplay` 的 attribute / whitelist（游戏侧暴露命令）。
4. 只想手动触发的流程，在 frontmatter 加 `disable-model-invocation: true`。
5. UI 定位类知识（界面根节点、识别规则、置顶判断）推荐用 `unityctl-project-skill-creator` 引导生成：对 agent 说「用 unityctl-project-skill-creator 为这个项目生成 UI 定位 skill」。

## 数据契约与示例

`schemas/` 固定了落盘文件和运行时文件的数据契约：

```text
schemas/config.schema.json
schemas/config.local.schema.json
schemas/bridge.schema.json
schemas/session.schema.json
schemas/unity-console-log.schema.json
schemas/summary.schema.json
schemas/log-rules.schema.json
schemas/interaction-actions.schema.json  # Bridge 交互命令产出的 interaction-actions.jsonl（逐行）
schemas/actions.schema.json          # unityctl record 产出的 actions.jsonl
schemas/recording-meta.schema.json   # unityctl record 产出的 recording-meta.json
schemas/scenario.schema.json         # unityctl scenario run/validate 的输入文件
schemas/scenario-result.schema.json  # unityctl scenario run 产出的 scenario-result.json
schemas/metrics.schema.json          # unityctl profile 产出的 metrics.jsonl（逐行）
schemas/build-report.schema.json     # unityctl build 产出的 build-report.json
```

`examples/` 提供最小可读样例：

```text
examples/unity-project-manifest/README.md
examples/unity-project-manifest/core-only.json
examples/unity-project-manifest/ugui-legacy.json
examples/unity-project-manifest/ugui-inputsystem.json
examples/unity-project-manifest/ugui-tmp.json
examples/unity-project-manifest/full.json
examples/unity-project-manifest/manifest.json          # 与 full.json 同内容的别名
examples/log-rules.json
examples/sessions/session.json
examples/sessions/unity-console.jsonl
examples/sessions/summary.json
examples/unity-agent-config/config.json
examples/unity-agent-config/config.local.json
examples/unity-agent-config/bridge.json
```

## 运行测试

Python 测试：

```bash
cd src/unityctl
uv run pytest tests -v
```

也可以从仓库根目录运行脚本：

```bash
scripts/run-python-tests.sh
```

Unity EditMode 测试，在仓库根目录下执行：

```bash
cd "$REPO_ROOT"
mkdir -p "$REPO_ROOT/.tmp/logs" "$REPO_ROOT/.tmp/test-results"

"$UNITY_BIN" \
  -batchmode \
  -projectPath "$REPO_ROOT/.tmp/unity-test-project" \
  -runTests \
  -testPlatform EditMode \
  -testResults "$REPO_ROOT/.tmp/test-results/editmode.xml" \
  -logFile "$REPO_ROOT/.tmp/logs/editmode.log"
```

Unity 测试命令**故意不传** `-quit` 参数；Unity 在测试运行写入结果 XML 后会自动退出。

也可以使用矩阵脚本按 fixture 跑 EditMode 测试（PR 集 4 组 / Full 集 9 组：NoUGUI/UGUI/UGUI+TMP × Legacy/InputSystem/Both）：

```bash
export UNITY_BIN="/Applications/Unity/Hub/Editor/2022.3.62f2/Unity.app/Contents/MacOS/Unity"
bash scripts/run-unity-matrix.sh --set full
```

未设置 `UNITY_PROJECT` 时，单次 EditMode 脚本会使用仓库内
`.tmp/unity-test-project` 作为临时 Unity project：

```bash
export UNITY_BIN="/Applications/Unity/Hub/Editor/2022.3.62f2/Unity.app/Contents/MacOS/Unity"
scripts/run-unity-editmode-tests.sh
```

## 本地模拟正式安装

在发布前验证 Release 产物安装路径：

```bash
scripts/install-local.sh
```

可选传入 Unity 项目路径，脚本会把 manifest 依赖改为 `file:<tgz绝对路径>`：

```bash
scripts/install-local.sh /absolute/path/to/UnityProject
```

脚本会：

1. 打包 UPM `.tgz` 到 `.tmp/packages/`
2. 构建 Python wheel
3. 用 `uv tool install --force <wheel>` 安装 CLI
4. 打印 `unityctl --version` 验证结果

## 打包 UPM

从仓库根目录运行：

```bash
scripts/package-upm.sh
```

产物默认写入 `.tmp/packages/`，也可以通过 `DIST_DIR` 指定输出目录：

```bash
DIST_DIR="$REPO_ROOT/.tmp/release" scripts/package-upm.sh
```

### 发布流程

**按发布批次升版。** 以上一个正式 `vX.Y.Z` 标签为基线：整批只有修复或不新增公开能力、不改变已有契约的优化，用 Patch（如 0.7.0 → 0.7.1）；有向后兼容的新功能用 Minor。同一候选阶段可以累计多个新命令或修复，只要候选版本已满足整批要求，就不重复升版。纯文档、测试或 CI 改动无需升版。提交和 PR 使用 `fix:` 或 `feat:`（可加 scope）；日常 CI 汇总未发布变更的最低升版要求并检查各组件的版本一致性。语义分类需要人工审阅。

```bash
# 例如，正式版 0.4.1 之后的兼容新功能批次使用 0.5.0；不打 tag
bash scripts/sync-version.sh 0.5.0
```

同步后更新包内 [CHANGELOG.md](packages/com.mk.unity-agent-bridge/CHANGELOG.md)，验证后随改动一起提交。普通分支推送不发布。

1. **已升版的候选**：确认对应提交在 `origin/main`，检查 CI，并在本机运行 `bash scripts/run-full-tests.sh`（Python + Unity 2022.3.62f2 的 9 种 EditMode 组合）。全量通过、得到明确发布授权后，为**已验收的提交**创建并推送同版本的 `vX.Y.Z` 标签。不要再次运行 `bump-version.sh`，否则会再升一次。
2. **尚未升版且已获得发布授权**：`scripts/bump-version.sh patch|minor|major` 可合并执行升版、测试和打标签；默认也会推送。`--no-push` 仍会创建本地标签，不适用于仅准备候选的场景。
3. 推送 `vX.Y.Z` 标签后，[Release 工作流](.github/workflows/release.yml) 会在 GitHub 托管 Runner 上自动：
   - 校验 tag 位于 `main` 历史上
   - 校验 tag 与 `package.json` / `pyproject.toml` / `__init__.py` 版本一致
   - 运行 Python 测试
   - 将包切出到 `upm` 分支，并创建 `upm/vX.Y.Z` tag
   - 创建 GitHub Release，附带 UPM `.tgz`、Python wheel 与 sdist

发布后，Unity 项目可通过以下方式引用：

```json
"com.mk.unity-agent-bridge": "https://github.com/mikko-ai/UnityRunBridge.git#upm/vX.Y.Z"
```

Python CLI 可从同一 Release 的 wheel 安装（见上文「从 GitHub Release 安装」）。
