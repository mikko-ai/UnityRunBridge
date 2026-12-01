# 条件路由：把已知状态交给 Scenario，不让模型每步猜

用于 Unity 2022.3 受控回归。**工程方写规则，Bridge 只读探针提供事实，CLI 选唯一分支，Scenario 用另一份 UI 证据验收。** 如果同一界面随时间、进度或等级变化，不要共用一套固定坐标，也不要因为实际按钮被禁用就推断本来不该开放。未知状态可交回 Agent 分析和汇报，不等于通过，更不自动派发点击或上传截图。

## 使用顺序

1. 确认这是获准的测试进程。征得工程方同意后，由工程声明 `gameplay.enabled: true` 和单独的 `gameplay.routeProbes`（在 `.unity-agent/config.json`）。这里只放审核过的**公开静态、无参数、无副作用、返回标量**的方法全名，例：`Demo.TestFacts.ReadLevel`。不需要把这些方法加入普通 `gameplay.whitelist`；反过来，普通白名单的方法不能当路由探针。Bridge 无法从签名证明方法无副作用；仅允许读受控种子或权威进度，不读 UI、不改状态、不返回账号或凭据。
2. 需要点击时，在 **Edit Mode** 提前使用 [UI 索引](ui-index.md) 完成 `ui-index sync`、`find`、`bind`；确认场景和唯一 Prefab 实例。路由 click 不会补绑定，也不接受动态凭证、普通点击、坐标、`force` 或按键。只选低风险操作；不自动领取、购买、提交真实数据或消耗资源。
3. 离线验证工件，然后核查运行态能力。相对路径以 Unity 工程根目录为基准。使用编辑器进入已准备好的场景和 Play Mode，不启动另一个正在采集日志的运行。

   ```bash
   unityctl scenario validate-routes Regression/event.routes.json
   unityctl doctor --scenario-routes
   unityctl scenario preview-routes Regression/event.routes.json
   unityctl watch
   # 另一个终端执行，自动产生 Watch 事件：
   unityctl scenario run-routes Regression/event.routes.json --session event-regression
   # 项目概览只用于发现本次会话；打开确认 ID 后的专属链接
   unityctl runs show scenario:<sessionId>
   ```

   `doctor --scenario-routes` 检查全部路由（包括可选的 UGUI 索引点击），不调用探针或修改工程。仅做预览时可用 `doctor --require-route POST gameplay/route-facts`。运行时还会检查所需端点；遇到旧 Bridge 或能力未证实就停，升级配置或依赖前要确认。预览仅观察，不创建会话、不写动作，执行会重新读取事实，不能拿预览结果批准后续动作。运行在已建立的 Play Mode 中，要求没有活跃 Bridge 会话；`session_busy` 时先让原流程正常收尾，不强行结束其他会话。新流程不会暂停或退出 Play Mode。

## 示例

`Regression/event.routes.json`：

```json
{
  "schemaVersion": 1,
  "name": "level-entry",
  "facts": {
    "level": { "type": "number", "probe": "Demo.TestFacts.ReadLevel" }
  },
  "routes": [
    { "id": "eligible", "when": [{ "fact": "level", "op": "ge", "value": 10 }], "scenario": "Regression/eligible.json" },
    { "id": "locked", "when": [{ "fact": "level", "op": "lt", "value": 10 }], "scenario": "Regression/locked.json" }
  ]
}
```

例如 `Regression/locked.json` 独立检查 Game View 对应的 UGUI 层级状态，不使用 `ReadLevel` 再做一次同样的比较：

```json
{
  "name": "locked",
  "steps": [
    { "action": "assert", "id": "locked-marker", "ui": { "scene": "Menu", "path": "Canvas/Locked", "activeInHierarchy": true } },
    { "action": "assert", "id": "entry-disabled", "ui": { "scene": "Menu", "path": "Canvas/Panel/Entry", "interactable": false } }
  ]
}
```

`eligible` 可先断言入口可交互，再加一个 `{"action":"indexed-click","root":"Assets/Menu","scene":"Assets/Scenes/Menu.unity","instanceRoot":"Canvas/Panel","controlId":"<find 返回的 64 位十六进制 ID>"}`，最后独立断言结果 UI，例如弹窗可见。层级断言用场景名称（如 `Menu`）；索引点击用场景资源完整路径。需要画面证据时可加 `screenshot`；它不是视觉语义断言。

## 判定和失败处理

- 一个分支的 `when` 是 AND。布尔与枚举支持 `eq/ne`；数值还支持 `gt/ge/lt/le`。枚举需声明 `values`；不接收任意文本作为事实。没有顺序优先级、兜底分支、嵌套跳转或表达式执行。
- 事实全部可用且仅一条分支满足时执行；没有匹配、多个匹配、缺值、类型错误、读取失败或过期都停止并返回非零。配置 `maxAgeMs` 默认 2000，范围 100–10000 ms，从批量请求开始计龄；这是观测窗口，不等于引擎事务。时间探针宜返回会影响决策的有效期布尔值，而非逐帧变化的数值。
- 点击前（含取完 Watch 点击前截图后）再次批量读取。即使仍然命中同一分支，只要任何事实变化也不派发。它不能消除复核到点击之间的竞态；最终还必须通过索引身份、场景、会话、射线和遮挡校验，不重选、不重试、不降级。执行失败但已派发部分指针事件时，以审计证据为准，不说成完全没动作。
- 分支只允许结构化 UI `assert/wait-for`、`screenshot`、最多一次 `indexed-click`。点击后至少有一个独立 UI 断言。真实断言矛盾是失败；读取错误是未核实；两种都不计通过。报告保持原 Scenario `passed/failed` 封套，细分见 `routing.decision`、`routing.recheck` 及步骤 `evidence.outcome`。
- Watch 与 `runs show` 记录规则、候选判定、事实 ID／来源／状态（不存原值）、步骤、断言、帧和耗时。截图仍可能含敏感信息，按工程授权处理。不配置 Midscene 或视觉模型，也不默认发送任何画面。旧 Scenario 的用法不变；不用路由就直接执行原 Scenario。
