# Unity 2022.3 · 本地实时监看

在同一 Unity 项目使用两个终端。先启动 Unity Editor，再开启监看服务：

```bash
unityctl --project /path/to/project watch
```

打开终端 JSON 中的 `url`，这是**项目最近记录**，不是本次运行链接。然后执行带 `--observe` 的 Scenario：

```bash
unityctl --project /path/to/project scenario run /path/to/scenario.json --observe
```

确认页面出现本次会话 ID 后，点「打开此会话专属页」。也可以用启动输出的 `sessionUrlTemplate` 填入本次会话 ID，或单独运行 `watch --session-id ID` 并打开实际返回的 `url`。固定页不会跟随其他会话；还没写入事件时显示等待，不显示旧截图。Bridge 离线与会话结果分开提示。关闭服务用 Ctrl+C，不会关闭 Unity。

固定会话结束后，点「播放回放」，可暂停、拖动进度、切换 1×／2×／4×，以及跳过步骤之间的长等待。回放使用保存的截图和事件，不重新执行操作；没有采集画面的步骤只显示操作和断言。压缩播放间隔不会改原始耗时。

- 顶部计时从会话开始算起，包括 Agent 等待下一步的时间；收到结束事件后定格。步骤里显示相对开始时间和单步耗时。若检测到中断但没有结束事件，只显示截至最后一条记录的时间，不把它当作完整耗时。
- 画面是按步骤获取的 PNG，不是连续视频。显式 Scenario 截图和失败断言的自动截图遵循原有设置；开启观察后，UGUI `click` 在点击前尝试留一帧，且只在点击与截图的原始渲染尺寸吻合时标记真实落点。没有可用截图时，步骤状态仍然会推进。
- 如果目标在 PNG 上可见，但 `hit-test` 的 UGUI 命中为空，先检查 Editor 的 Game View。固定渲染分辨率过大时，部分可见控件可能超出 Unity 用于射线检测的屏幕边界；可切换到同宽高比且更小的固定分辨率（如竖屏 `720×1280`），重新截图和探测后再点击。不要用强制点击或沿用旧帧来绕过检查。
- `--observe` 默认关闭，没有额外截屏。开启时仍受项目截图开关、`onScenarioStep`、失败截图开关及配额限制。建议给监看用例保留足够配额；自动截图在快变画面上不能代替视觉断言。
- 稳定的声明式 Scenario 可用 `--observe-frames keyframes`：跳过自动点击前帧，但仍记录点击步骤，保留显式截图和按配置采集的失败证据。没有对应帧时不会展示点击标记。该选项不改变 Agent 按截图坐标点击的新鲜帧要求。
- 监看只读，且只绑定本机回环地址，访问地址含随机凭据。不要分享该地址或转发端口。截图不会上传，也不需要 Midscene 或模型。
- 运行事件与现有会话产物相邻保存：`.unity-agent/sessions/<id>/run-events.jsonl`。页面可监看启用了观察的 Scenario 或显式记录的 Agent 会话，不把 UTF 或 Midscene 报告当作实时进度。

## 可复跑验收

```bash
node --test src/unityctl/tests/test_watch_ui.cjs
uv run --project src/unityctl --locked --no-dev python scripts/run-unity-smoke.py watch --unity /path/to/Unity.app
```

需要桌面会话。临时示例会跑通过和预期失败两轮，检查实际 Unity 运行期间 API 可读到步骤与点击标记、失败现场可回看，并保留 JSON 与截图。无需模型。

## 监看当前 Agent 自己执行的步骤

不启动 Midscene。让具备看图能力的 Agent 读取 Unity Editor Game View 的 PNG，然后把明确需要展示的命令放进 `agent-run step`。页面仍是只读，本身不执行任意命令。

```bash
unityctl agent-run start --name "弹窗验证"
# 从输出复制 sessionId 给 SID；另一个终端执行输出的 watchCommand
# 即 unityctl watch --session-id "$SID"，打开它实际打印的专属链接
unityctl agent-run step --session-id "$SID" --why "进入 Play Mode" -- play
unityctl agent-run step --session-id "$SID" --why "查看点击前的画面" -- snapshot --max-long-edge 640
# 查看返回的 PNG；把坐标、图片尺寸及 referenceScreen 尺寸替换成此次截图的实测值。
unityctl agent-run step --session-id "$SID" --why "按画面定位蓝色按钮" --frame screenshot-1.png -- \
  click-at --x 320 --y 180 --image-width 640 --image-height 360 --reference-width 1280 --reference-height 720
unityctl agent-run step --session-id "$SID" --why "验证焦点确实到了确认按钮" \
  --expect 'result="confirm"' -- gameplay invoke UnityRunBridge.Examples.UiReviewDemo.FocusedControl
unityctl agent-run step --session-id "$SID" --why "留存点击后的画面" -- snapshot --max-long-edge 640
unityctl agent-run step --session-id "$SID" --why "结束测试并退出播放" -- stop
unityctl agent-run finish --session-id "$SID"
```

该示例的 Gameplay 探针需按弹窗示例说明启用。只在独立测试项目开放探针。监看显示主动提供的操作理由、实际执行的命令、点击标记和依 CLI JSON 自动比较的预期/实际结果；不记录内部推理。若没有成功的结构化断言，结束状态为“未断言”，不是“已通过”。出错后不要自动重试点击；再次点击前重新截图。不要在理由、探针命名或参数里写入秘密。暂不监听 Agent 在记录命令之外的行为。

历史 Agent 会话同样支持 `unityctl runs list --kind agent` 和 `unityctl runs show agent:ID`。

## 动态画面的连续预览（可选）

若正在运行已授权的 [实时视觉控制](unityctl-realtime-vision.md)，使用 `unityctl watch --session-id ID --realtime`，或用 `vision run --watch` 一起启动。停流或画面过期会清空实时区，不会继续显示上次画面。落点只与相同帧关联，输入排队不表示游戏已响应。只读预览与历史步骤 PNG 分开，本身不启动新采样或模型，也不能派发操作。

## 条件路由的监看与回放

`scenario run-routes` 自动记录 Watch 事件。除步骤外，还会显示规则、候选及其判定、已选分支、只读事实状态和点击前复核。拒绝分支时不会伪造点击记录；如果因证据不可用而停止，会提示“未核实”。查看旧运行可使用 `unityctl watch --session-id <id>` 或 `unityctl runs show scenario:<id>`。规则和复核记录不包含探针原值。
