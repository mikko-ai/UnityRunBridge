# Unity 2022.3 · Game View 连续手势

`game-view-gesture` 负责把一段带时间的绝对指针轨迹交给 Unity 玩家输入，而不是直接调用 UGUI 回调或项目内部玩法方法。它适用于拖动物体、移动镜头等跨帧动作；它不决定目标、不判断游戏是否响应，也不包含通关策略。

## 前提与范围

- 主 Game View 必须在前台、已聚焦、正在运行且未暂停。首版是单指针、主显示器和未锁定的绝对坐标；不支持鼠标光标锁定、系统级鼠标转发、键盘、多点和后台执行。
- 已提供 `input-system` 后端：项目安装 Input System 1.7.x 至 2.0 之前且启用 Input System，或选择 Both 并且游戏确实读取新输入系统。虚拟鼠标不移动系统光标，不要求 macOS 桌面输入权限。不依赖 UGUI。
- **Legacy Input 尚无已验收的生产后端。** `Input.GetMouseButton` 等旧接口不读取 Input System 虚拟设备。在 Both 项目中，若游戏只读旧接口，本能力也不能使游戏响应。缺后端不改设置、不发送其他输入、不降级到 UGUI。

## 调用

```bash
unityctl doctor --require-route POST game-view-gesture/start
unityctl game-view-gesture status
unityctl snapshot
# 读取上一步返回的 gestureFrameToken，并根据同一张截图写轨迹；不要再次截图后复用旧值。
unityctl game-view-gesture run --backend input-system --trajectory ./gesture.json --frame-token "$TOKEN"
```

从当前 `snapshot` 取得原始 `referenceScreen`，不是缩放后的 PNG 尺寸。先核对真实画面、操作授权和目标；从缩放图读点时，把坐标分别乘以原始宽／图宽、原始高／图高。轨迹基于 Game View 左上原点，所有点都在参考画面内；第一个点为 0 ms，之后严格递增，总长 100–10000 ms，共 2–128 点。轨迹采用按时间插值，每个可用玩家帧至多推进一次。例如：

```json
{
  "referenceWidth": 1280,
  "referenceHeight": 720,
  "points": [
    {"atMs": 0, "x": 380, "y": 260},
    {"atMs": 300, "x": 580, "y": 260},
    {"atMs": 500, "x": 580, "y": 260}
  ]
}
```

`gestureFrameToken` 只对应当前 Editor 的最新截图，接受一次手势后立即失效。即使分辨率不变，场景、Game View 或运行会话已改变也不能复用。收到 `gesture_frame_stale` 时重新截图并重新核对轨迹，不仅是替换凭据。凭据不冻结游戏；同一场景中的界面变化仍需由调用方核对。

`--no-wait` 只表示 Bridge 接受任务；使用 `game-view-gesture status --job-id ID` 查终态，以及 `game-view-gesture cancel --job-id ID` 取消同一任务。失焦、改变视口或场景、退出 Play Mode、设备变化、玩家帧停顿或脚本重载时停止并释放虚拟设备。遇到中断先查看当前现场和任务状态，不要重放。Bridge 以 JSONL 记录启动、终态和实际派发的采样点，默认落到运行的 `artifacts/game-view-gestures.jsonl` 或本机 scratch。

### 明确授权后聚焦主 Game 标签

项目授权人可在现有 `.unity-agent/config.json` 中合并 `"interaction": {"allowGameViewFocus": true}`，默认关闭。不修改其他配置。Unity 已在桌面前台、处于空闲 Play Mode 时，可执行 `unityctl game-view-gesture focus --confirm`，单次选中现有主 Game 标签。不启动窗口、不把后台应用切到前台、不发送玩家输入、不改变手势守卫。命令结束后**重新查询 status 并截图**，旧帧不能用于派发。

需要在同一份 Watch 留痕时，按顺序执行：

```bash
unityctl agent-run step --session-id "$SID" --why "检查主 Game View" -- game-view-gesture status
unityctl agent-run step --session-id "$SID" --why "已授权，选择主 Game 标签" -- game-view-gesture focus --confirm
unityctl agent-run step --session-id "$SID" --why "聚焦后重新检查" -- game-view-gesture status
```

只读检查成功与可以派发是两件事：未就绪的 status 步骤仍可成功取得回执，但 Watch 会显示明确的拒绝原因。检查本身不消费截图；聚焦步骤要求重新截图。若 Unity 在后台，请先人工切到前台，不重试抢焦点。

## 看运行证据

Agent 可将手势放进有记录的步骤，必须使用本会话最新截图 `--frame`（会话自动提交该帧的凭据，不另传 `--frame-token`），不能使用 `--no-wait`，不允许把工具的回执当成验收断言：

```bash
unityctl agent-run step --session-id "$SID" --why "拖动到目标位置" --frame screenshot-1.png -- \
  game-view-gesture run --backend input-system --trajectory ./gesture.json
```

Watch 将发送过的轨迹叠在该参考截图，文字同时报告是否释放。画面不是连续录屏；输入结果不代表移动、旋转或业务结果正确。再用新的结构化查询或截图验收目标响应。不要把轨迹图、项目画面或本机 Watch 地址发送到未授权的位置。
