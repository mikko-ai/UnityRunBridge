# unityctl reference：UI 操作 / 截图 / 录制

适用场景：模拟 UI 操作（click/input/set-value）、截图（snapshot）、录制语义动作（record）。命令输出均为 JSON 信封（成功 `{"ok": true, ...}`，失败 stderr `{"ok": false, "code", "message"}`）。

**Capability 依赖（0.3.0+）**：

| 命令 | 所需 capability | 项目可选依赖 |
|------|-----------------|--------------|
| `snapshot` | `capture` | 无（Core） |
| `click` / `click-at` / `input` / `set-value` | `interaction` | `com.unity.ugui` |
| `record` | `recording` | `com.unity.ugui`（指针后端另需 Legacy Input 或 Input System） |

缺 UGUI 时 Bridge 不声明 `interaction`/`recording`，CLI 返回 `bridge_capability_missing`。完整安装约 **34 路由 / 9 capability**；Core-only（NoUGUI）约 **25 / 7**。TMP 文本控件需额外安装 `com.unity.textmeshpro`；Input System 项目请将 Active Input Handling 设为 Input System Package 或 Both。

## 截图（需 Play Mode）

`unityctl snapshot` 截取当前 Game View 画面并落盘为 PNG，用于给多模态模型看画面或留存证据；底层是异步 job，命令会自动轮询直到完成。需要可读取的 Play Mode 游戏渲染纹理；如果 Game View 不可见或 Unity 无法提供该纹理，命令报错，不改截 Editor 窗口或显示器。

```bash
unityctl snapshot                                    # 默认 reason=agent，落到当前 session 的 artifacts/ 或 .unity-agent/scratch/
unityctl snapshot --reason assert_failure            # 标注触发原因（不同 reason 独立计入配额）
unityctl snapshot --max-long-edge 800                # 单次覆盖输出长边像素上限
```

- 只在 Play Mode 且非 batchmode 下可用；受 `config.json` 里 `capture.screenshot` 配置项管控：`enabled`（总开关）、`allowAgentRequest`（是否允许 `reason=agent` 的主动请求）、`maxPerSession`（配额）、`maxLongEdge`（默认输出长边像素上限）、`agentImageAccess`（`allow`/`deny`，约定多模态模型是否可读取截图内容，Bridge 不做强制）。
- 输出的 `path` 字段是 PNG 的绝对路径；是否把这张图喂给自己（多模态读取）应遵循 `agentImageAccess` 的约定。

## Game View 连续手势（玩家输入，不是 UGUI 回调）

仅对明确获准的测试进程操作。用 `doctor --require-route POST game-view-gesture/start` 核验能力，再用 `game-view-gesture status` 核验前台主 Game View 和后端。首版仅 `input-system`，适用于实际读取 Input System 的项目，不支持 `Input.GetMouseButton` 的 Legacy 路径、光标锁定、后台运行或其他显示器。无后端就停，不改项目设置、不改用 UGUI 伪造成功。

```bash
unityctl snapshot
unityctl game-view-gesture run --backend input-system --trajectory ./gesture.json --frame-token "$TOKEN"
unityctl game-view-gesture status --job-id JOB
unityctl game-view-gesture cancel --job-id JOB
```

轨迹 JSON：`{"referenceWidth":1280,"referenceHeight":720,"points":[{"atMs":0,"x":380,"y":260},{"atMs":500,"x":580,"y":260}]}`。使用本次实际的 `referenceScreen`；横纵坐标为原始 Game View 左上像素，非缩放图像像素。2–128 个点严格按时间递增，100–10000 ms。直接运行时 `$TOKEN` 是同一张最新 `snapshot` 的 `gestureFrameToken`；Agent 记录用 `agent-run step ... --frame FILE -- game-view-gesture run ...` 自动绑定，不另传凭据。场景或 Game View 变更、更新截图、凭据已消费时，重新截图并核对整条轨迹，不仅是更新凭据。不能用同一步的回执做断言；另用允许的只读状态或新画面验证。如果被拒绝或中断，先查任务和当前现场，不要盲目重放。

## 从截图像素点击（需 Play Mode + UGUI）

先运行 `unityctl snapshot` 获取原始 PNG 的 `width` / `height` 和未缩放的 `referenceScreen.width` / `referenceScreen.height`。点击图像左上坐标系中的点；不要把 `referenceScreen` 尺寸当作截图尺寸。读取或传输给模型前核对 `agentImageAccess`，该字段不是上传授权。

```bash
# 示例：640×360 PNG 来自 1280×720 Game View；将像素和尺寸替换为本次截图的值
unityctl click-at --x 320 --y 180 --image-width 640 --image-height 360 --reference-width 1280 --reference-height 720
```

只向最上层 UGUI 射线命中派发事件，不搜索遮挡层下面的按钮；不支持 `--force`。收到 `game_view_resized` 时重新截图、重新定位；其他点击失败不要无条件重试（指针事件可能已经派发）。尺寸相同不代表页面没变，操作后要核对结果。能确定目标节点路径时优先使用 `click`。

## UI 操作（点击/输入/设值，需 Play Mode + UGUI）

`click`/`input`/`set-value` 是模拟真实用户操作 UGUI 的顶层命令（跟 `play`/`stop` 同级，不是 `interaction` 子命令组），底层直接派发 Unity 事件系统的事件链（`IPointerDownHandler`/`onValueChanged` 等），不是修改内部状态。目标节点用 `hierarchy` 的 `path` 或 `instanceId` 定位。

### 目标定位约束（必须遵守）

- 截图仅用于理解当前画面与验证操作结果。截图可能经过长边缩放，尺寸不等于运行时屏幕；**禁止从截图像素坐标推导点击目标，也禁止选择视觉位置“最近”的按钮**。
- 执行 `click` / `input` / `set-value` 前，必须通过 `hierarchy find` / `tree` / `inspect` 将目标解析为唯一的 `path` 或 `instanceId`，再按语义节点操作。
- 查询返回多个候选时继续用节点名称、文本、组件、父子路径或 active 状态消歧；仍无法唯一确定时列出候选并请求用户确认，不得猜测。
- 当前交互命令只支持 UGUI `GameObject`。UI Toolkit 的 `VisualElement` 不属于 `Transform` hierarchy；在 Bridge 提供对应语义查询与交互能力前，不得退化为截图坐标点击。

### 自适应探索闭环

未知流程或下一步依赖当前状态时，每一步必须：

1. 用 `hierarchy find` / `tree` / `inspect` 消歧为唯一 `path` 或 `instanceId`。
2. 直接执行一条 `unityctl ...`，不要把未知多步流程打包成一次性长 shell/Python。
3. 保留完整 JSON 回执；需要复盘时对照当前 session 的 `artifacts/interaction-actions.jsonl`（无 session 时位于 `.unity-agent/scratch/`）。
4. 用 hierarchy / gameplay / log 验证预期业务变化。
5. 必要时截图理解或复核画面，但不得由像素推导点击目标。
6. 根据验证结果再决策；`occluded` 时先读取并处理 `blockedBy`。

已知、稳定、可复跑的流程使用官方 `unityctl scenario`。

### 三级证据

- L1：命令到达且未被参数/能力门拒绝，不能宣称成功。
- L2：`click` 的 `clicked`/`events`，或 `input`/`set-value` 对应 adapter 已接受并应用，仍不能宣称业务成功。
- L3：hierarchy / gameplay / log / snapshot 显示业务状态符合意图，才可宣称“界面已打开”或其他业务成功结论。

只有 L3 能宣称界面或业务成功；L1、L2 只能说明命令或适配器层已执行。

### 禁止项

- 未知探索使用一次性长 shell/Python。
- `|| true` 吞错。
- grep `"clicked"` 代替 JSON 语义。
- 无观测空等。
- 截图像素/欧氏距离选最近按钮。
- path 含 `[index]` 时不加引号。
- zsh 函数使用 `local path=`，因为会绑定并破坏 `PATH`。

```bash
unityctl click MainCanvas/ShopWindow/BuyButton              # 默认对目标 screenRect 中心做射线验证
unityctl click MainCanvas/ShopWindow/BuyButton --force      # 跳过射线检测，明知可能被遮挡也强制派发（调试用）
unityctl input MainCanvas/Login/NameField --text "Alice" --submit   # 写入文本并触发 onEndEdit/onSubmit
unityctl set-value MainCanvas/Settings/VolumeSlider --value 0.5              # Slider/Scrollbar 用数字
unityctl set-value MainCanvas/Settings/MusicToggle --value true              # Toggle 用布尔
unityctl set-value MainCanvas/Settings/Scroll --value '{"x": 0.5, "y": 0.2}' --component ScrollRect
```

- `click` 默认走射线验证：命中另一个元素则返回 `occluded` 并带 `blockedBy`（遮挡者的 path），命中链上没有点击处理器返回 `no_click_handler`；成功时返回 `clicked`（实际响应者 path）、`raycastHit`、`events`（实际派发的事件名列表）。只返回派发事实，不等待游戏反应——后续状态验证请配合 `hierarchy inspect` 或 `snapshot`。
- `set-value` 只支持固定组件列表（`Slider`/`Toggle`/`Scrollbar`/`Dropdown`/`TMP_Dropdown`/`ScrollRect`），`--value` 按 JSON 解析（数字/布尔/对象）；节点上有多个可设值组件时必须显式传 `--component`，否则返回 `ambiguous_component`。`TMP_*` 需项目已安装 TMP。
- 三个命令都要求 `editorState == "playing"`（暂停中也拒绝），否则返回 `not_in_play_mode`；场景里没有 `EventSystem` 时返回 `no_event_system`。

## 录制 UGUI 语义动作（需 Play Mode + UGUI）

`unityctl record` 把手工操作（点击、输入框失焦）录成结构化的 `actions.jsonl`，用来事后复盘、或作为 Phase 3 `scenario from-recording` 生成回放草稿的原料。只录 UGUI 语义动作（按 `path` 记录，不是坐标/像素），不录非 UI 的 gameplay 输入（WASD/摇杆等）。

```bash
unityctl record start                              # 不指定目录时落到当前 session 的 artifacts/，无 session 落 .unity-agent/scratch/
unityctl record start --latest                     # 显式落到最近 session 的 artifacts/
unityctl record start --session-path <path>        # 显式落到指定 session 的 artifacts/
# 手工点击/输入若干次……
unityctl record status                             # 查看是否在录制、已录制多少条
unityctl record stop                                # 停止录制，返回 actionsPath / actionCount / interrupted
```

- 产物两份：`recording-meta.json`（开始时间、activeScene、loadedScenes、屏幕分辨率、sessionId）与 `actions.jsonl`（每行一条动作，`click` 带 `screenPos` 附注、`input` 带失焦时的最终文本；两者都带 `scene` + `path`，多场景场景下用于消歧）。
- domain reload 或退出 Play Mode 会打断录制（监听状态无法跨越这两者存活）；`status`/`stop` 会如实返回 `interrupted: true`，已落盘的动作不会丢失，只是不会再有新动作被追加。
- 若项目未启用任何受支持的输入后端，`record start` 可能返回 `no_input_backend`（检查 Player Settings 的 Active Input Handling）。
- 回放不在本命令的范围内：`actions.jsonl` → scenario 草稿的转换由 `unityctl scenario from-recording` 承接（见 `scenario.md`）。
