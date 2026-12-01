# Watch、测试提速与连续手势修复计划

> 状态：P0–P3 已完成本机验收。通过 `superpowers:executing-plans` 分阶段实施；验收通过不等于授权提交、升版或发布。

**目标：** 每次只看自己的运行，结束后能快进回放；用数据减少测试等待；让 Unity 游戏实际收到连续手势，而不只是工具返回成功。

**架构：** Watch 继续从本地运行记录读取，不新增控制入口；稳定测试复用 Scenario 和已有 UI 索引。连续手势单独验证游戏的输入层，不修改现有 UGUI 点击和拖拽的语义。

**范围：** Unity 2022.3（在 2022.3.62f2 验证）、Python CLI、本地 Watch、Unity Editor Bridge。不依赖 Midscene、视觉模型或 OpenCV。冷启动、热启动、已知 UI 流程和实时输入分别测量。

**通用性门槛：** [项目规则](../../../AGENTS.md) 适用于本计划全部阶段。不在 CLI、Bridge、Watch、Scenario 执行器或内置 Skill 引入游戏专属账号、场景、节点、第三方插件和策略。工具按 Unity 输入后端或能力判断；业务流程和预期由使用方通过 Scenario、项目 Skill 或夹具声明。通用能力的交付门槛是仓库自有夹具，不是某款游戏跑通。

## 真实项目反馈（用于复现，不是产品规格）

| 真实会话 | 总耗时 | 命令执行 | 相邻步骤之间 | 截图 |
| --- | ---: | ---: | ---: | ---: |
| `2026-11-30_073953_new-account-20min` | 999.71 s | 85.79 s | 873.68 s | 23 |
| `2026-11-30_080514_new-account-20min-b` | 779.96 s | 34.61 s | 683.07 s | 18 |

剩余时间在首个步骤前或最后一步后。相邻步骤间隔不等于模型耗时；里面也有读取证据、人工或 Agent 操作、主动等待。已确认旧 Watch 链接可以从第一次指向第二次会话；两次记录均没有 Unity Console 产物。跑酷只证实点按和一次 UGUI 拖拽未换道，尚未证实真实滑动能转向或通关。

## P0 — Watch 绑定本次运行

**入口：** [watch.py](../../../src/unityctl/unityctl/watch.py)、[cli.py](../../../src/unityctl/unityctl/cli.py)、[agent_run.py](../../../src/unityctl/unityctl/agent_run.py)、[Watch 页面](../../../src/unityctl/unityctl/watch_assets/watch.js)、[Watch 测试](../../../src/unityctl/tests/test_watch.py)。

- [x] 先写回归：A 已结束；打开 B 的专属入口时 B 还没有首条事件，必须返回 B 的 ID、空事件和等待状态；A 的截图从 B 的入口请求时拒绝。B 开始、掉线和重连后，ID 仍是 B。增加同秒运行、未知会话、恶意路径、错误凭据、浏览器请求失败的反例。
- [x] 将 Watch 的项目入口与会话入口分开。保留 `watch` 给已有调用方，但标成「项目监看／最近记录」，不能冒充新验收的链接。固定入口从测试启动返回的 `sessionId` 生成；若 Watch 未启动，流程给出含 ID 的 `watch --session-id` 启动方式，只有服务真的监听才报告可打开的 URL，不自动开启常驻后台服务。Agent Skill 只给用户本次的专属链接。
- [x] 固定入口仅按目标 ID 查状态、事件和截图。会话元数据已创建但还未有首条事件时显示「等待本次运行」；完全未知的 ID 显示「找不到会话」；两者都不回退到最近会话。Bridge 连接状态和运行状态分开；本次连接丢失可显示本次最后证据，但要标明时间和已断连。历史回看即使 Editor 不在线也可用。复用回环、随机凭据及文件校验；不把 URL 凭据写进持久运行记录。
- [x] 验收：从另一终端连续启动两次运行，每次页面显示不同 ID；旧页不跳到新会话，新页在无事件、掉线、正在执行和结束时均不显示旧图。现有显式历史入口和四类运行记录兼容。

## P1 — 先验真实手势，再决定是否产品化

**入口：** [GameViewSurface.cs](../../../packages/com.mk.unity-agent-bridge/Editor/Core/GameViewSurface.cs)、[现有 UGUI 手势执行器](../../../packages/com.mk.unity-agent-bridge/Editor/Features/Interaction/InteractionGestureRunner.cs)、[smoke 脚本](../../../scripts/run-unity-smoke.py)。两类手势要分开，新能力不走现有 UGUI `drag` 的回调路径。

- [x] 先在合成 Game View 夹具里建立真实输入正反例。夹具直接读取 Legacy Input，记录按下、跨帧位移、保持和释放及目标物位置：单点击和 UGUI 拖拽不可冒充底层滑动，真实按住移动必须造成位移。在 New Input System／Both 配置也探测实际可用的输入通路，不能用其成功来代替 Legacy Input 成功。
- [x] 在本机前台 Game View 优先验证真实鼠标路径：窗口焦点和尺寸核验通过后，在有效画面内按下、移动、保持并释放。用两个不同夹具证明可复用，例如「无 UGUI 的世界物体拖动」和「连续拖动调整相机视角」，分别断言位移或角度变化。若环境缺少桌面输入权限，或某后端收不到输入，报告不支持或未验证；不关闭 macOS 安全设置、不绕过到游戏内部函数，不依赖 EasyTouch 等第三方插件。
- [x] 夹具确认实际输入和场景响应后，再实现通用、显式启用的连续手势：一次命令交给本地执行器按时间运行有界轨迹，包含按住、跨帧移动和释放。按启动时同一 Editor、Play Mode、Game View、有效坐标及前台焦点约束执行；开始前核验画面尺寸和映射，执行中发现失焦、切窗口、尺寸变化、退出 Play Mode、取消或超时立即停止并释放。每个 Editor 同时只允许一个输入执行者，不静默切换后端、重试或复用过期画面。
- [x] 交付时区分「工具已派发输入」「目标已响应」「项目断言已通过」，各用独立证据；Watch 记录手势时间、轨迹和失败原因。验证正常、失焦、取消、退出、并发和跨窗口负例。首版交付输入原语，不内置实时玩法策略，不承诺替任何游戏自动通关。

## P2 — Watch 时间线回放

**入口：** [run_events.py](../../../src/unityctl/unityctl/run_events.py)、[Watch 页面](../../../src/unityctl/unityctl/watch_assets/watch.js)、[Watch UI 测试](../../../src/unityctl/tests/test_watch_ui.cjs)。

- [x] 先用仿真时钟测试同刻事件按序号稳定排序、暂停、拖进度、倍速、跳长等待、缺图、断连和会话切换；枯竭的时间线不能凭空多出步骤。
- [x] 使用已有事件时间戳与已登记的 PNG。添加「播放／暂停」「进度」「1×／2×／4×」「跳过长等待」；默认回放建议为 2×、跳过长等待可切换。建议初始阈值：原时间轴单段空白超过 3 秒时，压缩到 1 秒后再应用倍速；原始时间戳和报告的实际总耗时不变。运行中的直播与历史回放分开，回放一次只处理一个会话。
- [x] 同步画面、当前操作、点击／手势和断言；没有旧帧时显示「该时段未采集」，点标记只显示在对应帧。使用 v0.7.1 历史记录从头播放到结束，外网断开或 Editor 关闭时本地 Watch 服务仍可读取历史；验证浏览器不会发出 Unity 写请求，也不向外发送画面。本批只做基于证据的回放，不做连续视频录制。

## P3 — 已知流程提速与证据校准

**入口：** [agent_run.py](../../../src/unityctl/unityctl/agent_run.py)、[scenario.py](../../../src/unityctl/unityctl/scenario.py)、[scenario_routes.py](../../../src/unityctl/unityctl/scenario_routes.py)、[Agent Run 测试](../../../src/unityctl/tests/test_agent_run.py)、[内置 Skill](../../../src/unityctl/unityctl/skill_assets/unityctl/SKILL.md)。

- [x] 先加可选的本地耗时统计。用单调时钟记录进 Play Mode、就绪等待、截图、查找、交互、断言；会话级另外记录步骤间隔。若调用方没提供 Agent 决策、人工干预或等待的开始／结束标记，归为「未归因间隔」而不是推算模型时长。分别报告冷启动、热启动和业务加载；不把游戏必须完成的等待算成工具优化收益。
- [x] 优化「条件等待 → 定位 → 交互 → 断言」这一通用流程：在两个不同合成场景（如异步加载后按钮可用、按状态出现不同弹窗）用声明式 Scenario 验证。等待使用方声明的目标状态，不按固定秒数盲等；索引／子树查找优先，关键步骤和失败时留图。遇到未知界面、遮挡或查询不完整就停给 Agent，不走普通点击兜底；任何仍基于画面的坐标点击保留最新帧、尺寸及命中校验。
- [x] 校准失败证据：`--expect` 区分路径错误（包括非法或越界数组下标）和有效路径上的值不匹配；`node.text`、对象字段数字键和 `nodes.0` 分别有明确测试。查找结果 `partial: true` 不得用零计数推断不存在。记录 Unity Console 的「采集中／未启用／不可用」，缺文件不能报告零错误，不能抢占其他活跃日志会话。记录输入动作仅显示类型、脱敏目标和结果；测试 CLI 返回、Watch 事件和运行产物都不含原文密钥或账号输入值。不能安全脱敏的输入，不加入记录链；截图亦不能假设已自动脱敏。并发继续拒绝第二个写步骤，但给出准确原因，不引导重放点击。
- [x] 对照：同一预热 Editor、同一初态和同一通过标准，交替跑逐步 Agent 与无模型 Scenario。两个独立合成场景每组至少 20 次，分别报告 p50／p95、截图数、模型调用数、超时和误通过。首轮目标：稳定片段 p50 至少缩短 30%、截图少至少一半、固定负例零误通过，且保留失败证据。冷启动长尾另行报告，不用来混算 Scenario 收益；单个真实项目的速度不代表跨项目收益。

## 复跑顺序与发布边界

1. P0/P2 的 Python、Node 定向回归（从仓库根目录）：

   ```bash
   bash scripts/run-python-tests.sh -k 'watch or agent_run or scenario_routes'
   node --test src/unityctl/tests/test_watch_ui.cjs
   ```

2. 本机 Unity 2022.3 合成工程：先 Watch 与索引负例，再覆盖连续手势与阶段性能。在实现阶段将新用例加进 smoke 入口；以下现有套件仍须回归：

   ```bash
   for suite in watch indexed-viewport state-routes records; do
     uv run --project src/unityctl --locked --no-dev python scripts/run-unity-smoke.py "$suite" || break
   done
   python3 scripts/eval-skill-triggers.py --check
   ```

3. **可选兼容性抽检，不阻塞通用能力交付：** 获得授权后，可在 `u3dclient` 复现 Watch 串台、抽检回放、对照同一短片段或确认原问题里的滑动响应；同初态不足以对照时只报现象。若遇到差异，先分类为通用工具缺陷、输入后端不支持或项目侧配置，不为它新增例外。不要与使用同一端口的 fixture 并跑；不提交、不推送该工程或其技能仓库。
4. 若只发布 Watch 串台与记录正确性修复，可单独按 Patch 候选 `0.7.2` 处理；若公开交付回放、真实手势或其他兼容新能力，整批按 Minor 候选 `0.8.0`，不为每个阶段单独升版。版本候选确定后再同步 CLI／UPM。发版前跑本机九配置与隔离分发验收；计划本身不授权升版、提交、推送、打标签、发布、更新全局工具。

**明确不处理：** 不修任何游戏的业务逻辑，不内置自动登录或通关策略，不绕过玩法，不默认传截图给模型，不恢复远端自托管 Unity CI。

## 本机实施进度（2026-11-30）

| 阶段 | 当前证据 | 剩余事项 |
| --- | --- | --- |
| P0 | 固定入口、项目概览标签、CLI 发现回环路由、跨会话帧隔离均已实现。两次合成 Scenario（一次通过、一次预期断言失败）实际使用独立 ID；第一条专属地址不随第二条跳转。已在隔离 Wheel／UPM 复测，未停止用户项目。 | 无已知缺口。 |
| P1 | 正式 CLI、Bridge、虚拟设备、审计和 Watch 已接入；九配置验证新 API 只随 Input System 后端注册。两个自有场景用隔离包实测前台拖动、同尺寸切场景后拒绝旧截图，以及取消、失焦、切 Game View、改尺寸和退出 Play Mode 时释放。最终包在 Both 的两个场景均完成完整前台验收，新增的帧停顿超时项均保留释放证据且设备计数为 0；较早 Input System-only 已完成当时的完整前台套件。 | Legacy 仍不支持：内部队列未触发 `Input.GetMouseButton`，macOS 原生投递未通过权限预检。Both 只有游戏实际读取 Input System 时才适用。 |
| P2 | 完成播放、暂停、原始时间进度、倍速、跳过空档、画面与步骤同步。Node 单测覆盖倒退、缺图和同刻排序等。真实 Chrome 用隔离候选 Wheel 打开正式 v0.7.1 生成的合成会话，在 Editor 离线时播放、暂停、跳到失败帧、返回最新画面，并核验 375px 窄屏；快进未改变总耗时。 | 无已知缺口。 |
| P3 | 已加分项计时和未归因间隔、层级数组断言、半截查询保护、输入脱敏、可选 Console 采集和 `--observe-frames keyframes`。最终轮的四类记录和两种条件路由集成通过。两场景各 20 对对照达到目标，详见下表。 | 无已知缺口。 |

两组合成对照均为预热 Unity 2022.3.62f2、同初态、同通过标准；对照脚本模拟 Agent 逐步取证和调用，但没有注入虚构的推理等待。两组均零模型调用、负例零误通过且保留截图。结果不能外推到实际游戏，也不包含冷启动或 AI 推理。

| 夹具 | 逐步操作 p50 / p95 | Scenario p50 / p95 | p50 缩短 | 截图 |
| --- | ---: | ---: | ---: | ---: |
| 等待入口就绪 | 2290.44 / 2795.91 ms | 1148.17 / 1206.20 ms | 49.87% | 40 → 20 |
| 状态分支弹窗 | 2225.60 / 2712.05 ms | 643.46 / 767.28 ms | 71.09% | 40 → 20 |

对照报告：`.tmp/unity-smoke/run-wuf58x__/{event,popup}/agent-speed.json`。此阶段 Python 554 项通过，Watch Node 6 项通过，Skill 检查 26 项通过。

恢复后的最终回归记录（均未升版、发布或修改用户工程）：

- Python 563 项、Watch Node 7 项、Skill 检查 26 项通过。
- Unity 2022.3.62f2 九配置：3222 通过、0 失败、42 按配置跳过。XML：`.tmp/watch-gesture-matrix.oK5jZB/results`。第一轮曾因新增三路由未更新精确契约失败；最终契约对照独立的适配器编译存在性，Legacy 仍比较原路由集合。
- 当前工作树构建到隔离 Wheel／sdist／UPM，安装后 `delivery`、`indexed-viewport`、`state-routes` 和 Both 玩家探针通过。证据：`.tmp/watch-gesture-final.RMoHvu/runtime`。条件路由套件另核验异步前置、重复和首次状态、遮挡拒绝和单次点击，未调用模型。日志中的预期断言失败均通过索引和证据反查。
- 正式 v0.7.1 离线回放截图：`.tmp/watch-gesture-final.RMoHvu/published-offline-replay/watch-replay.png`；两个历史会话来自同版官方 Wheel／UPM，未连用户项目。
- 用正式 v0.7.1 在自有夹具分开记录了 Editor 就绪：无 Library 10.81 秒，有 Library 5.03 秒（各一次，非性能门禁）。证据：`.tmp/watch-gesture-final.RMoHvu/published-history-startup-timing.json`。上表的 Scenario 对照只用预热 Editor；其中等待入口夹具仍要求真实就绪，不把启动耗时或业务等待计作优化幅度。
- 加严 P1 实机验收脚本：中断前要求玩家确实读到虚拟指针按下；取消、失焦、改尺寸或退出后由独立 Editor 夹具核对虚拟设备已移除，改尺寸还要核对实际视口。隔离包的 Both 玩家探针实测两个夹具均由 1080×1920 改为 720×540，退出后残留虚拟指针数为 0。证据：`.tmp/watch-launchservices.arKKBH/fixture-controls/run-zz56tnnh/*/pointer-fixture-controls.json`。这只验证探针和夹具控制，不能代替正式命令的中断验收。
- 另以 macOS 正常启动方式新开独立测试实例，仍未获得实际前台焦点，正式验收等待后返回 `game_view_application_background`；未发送输入，已关闭该夹具，未触碰用户的 Unity 实例。证据：`.tmp/watch-launchservices.arKKBH/foreground-smoke.log`。
- 用隔离 Wheel／UPM 在两个自有夹具实际调用正式命令：Edit Mode 都返回 `not_in_play_mode`，后台 Play Mode 都返回 `game_view_application_background`；四次请求都没有创建手势任务或虚拟设备。脚本尝试两套夹具后仍以非零退出，保留「仅拒绝路径通过、前台验收未执行」的区别。证据：`.tmp/watch-pointer-guards.Pv1vcn/runtime/run-23_2pj5q/*/production-refused-*.json`。
- 增加 Input System 适配器的输入所有权回归：已有鼠标按住时拒建虚拟设备；另一个设备接管时不再判定虚拟指针为当前设备，移除虚拟设备不会重置接管设备的坐标或按键。Unity 2022.3.62f2 无 UGUI＋Input System 为 319 通过、0 失败、6 跳过，UGUI＋TMP＋Both 为 382 通过、0 失败、4 跳过；两个新增用例在两种配置中均通过。证据：`.tmp/watch-pointer-ownership.VuraPo/results`。这是适配器回归，不是前台命令验收。
- P1 跨窗口负例使用第二个 Game View，而非重复用普通失焦代替窗口切换：前台时要求记录到第二个窗口真正接管焦点，并且旧手势终止、虚拟设备移除。Input System-only 探针在两个自有场景已实测能创建和关闭不同实例；后台状态下 `focusedViewId` 为 0，未执行前台中断验收。证据：`.tmp/watch-alternate-view.JFTBmy/runtime/run-8ao25iva/*/pointer-fixture-controls.json`。
- 2026-12-01，在用户确认可切前台后，从当前终端用隔离 Wheel／UPM 依次启动两个自有场景，各等候 240 秒。两者仍报 `game_view_application_background`；没有注册虚拟设备，脚本非零退出并清理了夹具。当前终端未能完成前台验收；下一次改由本机桌面终端启动，仍使用相同正式命令和前台门禁。证据：`.tmp/watch-foreground-dec01.ZOUn78/input-system/run-edqzrh01/*/production-refused-unfocused.json`。
- 2026-12-01，按确认补连续手势的截图绑定与诊断。Bridge 在接受任务前匹配最新截图、当前场景、会话和 Game View；同尺寸也不放行上下文不匹配的旧截图，接受后凭据作废。直接命令用 `--frame-token`，`agent-run --frame` 自动绑定；Watch 不返回凭据。Unity 2022.3.62f2 九配置 3288 通过／0 失败／42 跳过，Python 566、Watch Node 7、Skill 26 通过。隔离包在两个自有场景验证连续截图凭据不同、尺寸一致，以及 Edit Mode 与后台提示分别准确、无虚拟指针创建。证据：`.tmp/watch-frame-binding.vxizgj/{results,runtime}`。同尺寸切换场景已经加入前台 CLI 验收；当前测试窗口仍被判为后台，该项和其他前台路径尚未实跑通过。
- 2026-12-01，用户报告已解锁后，由 Codex 终端再启动两个自有场景。两者在 150 秒等待内均未通过前台检查，未创建手势任务或虚拟设备。证据：`.tmp/front-after-unlock.BfINeu/results/run-692lln1d/*/production-refused-unfocused.json`。尚未确认测试窗口是否出现在用户桌面；不能仅凭此次结果断言锁屏或启动方式是根因。
- 2026-12-01，再次启动后两套自有场景均进入前台（Unity 2022.3.62f2、Input System-only、隔离 Wheel／UPM）。切换活跃场景的前后尺寸保持 1080×1920，旧截图均返回 `gesture_frame_stale`，未创建手势任务或虚拟设备；重截后真实玩家输入使物体移动约 1.62 个单位、镜头转动约 16.20°，玩家收到释放且无虚拟设备残留。取消／失焦／切窗口／改尺寸均有释放结果。另一个退出 Play Mode 用例在两套夹具都失败：通用任务终态 `play_mode_exited` 且 `result: null`，同任务 ID 的 JSONL 审计为 `gesture_play_mode_ended`、`released: true`，因此不能说整体套件通过。证据：`.tmp/front-retry.9NAlrn/results/run-igk267p3/world-object` 和 `.tmp/front-retry.9NAlrn/camera-retry/camera`。
- 修复上述退出 Play Mode 结果丢失：JobManager 先允许运行中任务的自身清理回调完成结果，再对剩余任务作通用失败处理；不依赖 Unity 事件订阅顺序。加三项回归，其中一项实际进入并退出 Play Mode。最终九配置 3315 通过／0 失败／42 跳过；首次实事件用例因测试迭代器的闭包跨域重载而报空引用，改成重载后初始化，原断言保留。最终隔离包的 Input System-only 正式前台套件在两个自有场景均退出码 0；两个退出任务均带 `gesture_play_mode_ended`、`inputDispatched: true`、`released: true`，独立设备计数为 0。Both 复跑两场景未获前台焦点，没有执行输入。证据：`.tmp/gesture-exit-fix.97m22y/{final-results,final-runtime,both-runtime}`。
- 恢复计划后核验 P2 的网络约束：隔离 Chrome 在 Editor 离线时，用候选 Watch 打开正式 v0.7.1 的历史会话，从头以 4× 播到结束，原始耗时不变。监听页面发出的请求，仅允许 Watch 同源 GET；共观察到 9 个（4 个为帧图），零写请求、零外发请求。审计不保存 Watch URL 凭据。证据：`.tmp/watch-both-front.OEeD1c/replay-network/network-audit.json`。
- 核验 P0 重连：回环测试让 Bridge 在线→离线→恢复；固定的 Watch 会话仍是该次运行，且在自己尚无帧时保持空白。Watch 定向 Python 4 项通过。P3 两组基准均交付了全部 20 个有效计时对（另有预热样本）；任何就绪或命令超时都会中断基准，因此该批计时样本的超时数是 0。
- 将 P1 的任务清理优先扩展到截止时间：JobManager 超时前允许运行中的手势释放设备并附带结构化结果，不再先把结果置空。Unity 九配置 3324 通过／0 失败／42 跳过，新增超时清理结果用例全通过。两个正式前台夹具另新增真实玩家帧停顿注入；Both 初跑及最新包复跑均被判为后台，尚未执行该前台用例。证据：`.tmp/watch-both-front.OEeD1c/{results,runtime,final-runtime}`。
- 用当前隔离包复跑 `delivery`、`watch` 和 `agent-speed`，均退出码 0。四类记录、两个互相隔离的 Watch 会话、两个合成场景的同标准计时均保持通过。最新 20 对有效样本的 Agent→Scenario p50／p95：异步入口 2073.08／2468.59 ms → 1126.72／1160.15 ms（p50 缩短 45.65%），状态弹窗 1777.94／2152.91 ms → 622.13／674.04 ms（缩短 65.01%）；两场景各 40→20 张截图、零模型调用、零超时、固定负例零误通过。证据：`.tmp/watch-both-launch.6vGbHK/regression-{delivery,watch,agent-speed}`。
- 同轮确认本机有控制台会话且未报告锁屏，再使用 macOS 正常应用启动入口打开 Both 的两个夹具。Unity 仍判定后台，未创建指针或发出输入，新增帧停顿前台验收仍未执行。只关闭这两个独立夹具。证据：`.tmp/watch-both-launch.6vGbHK/runtime/run-lo18pw9j/*/production-refused-unfocused.json`。
- 同一最终包的纯 Input System 复验也没有取得前台焦点，拒绝证据见 `.tmp/watch-foreground-final.u06Rap/input-only/run-f6e2p28e/*/production-refused-unfocused.json`。保留较早两场景的纯 Input System 正式成功证据，但不把它当作新增帧停顿用例或 Both 的成功。桌面人工启动脚本指向当前包：`.tmp/watch-foreground-final.u06Rap/verify-on-desktop.command`；不改任何安全门槛或启动用户项目。
- 2026-12-01，用户可配合切前台后，当前隔离最终包的 Both 正式套件首次完整通过（退出码 0）。仅启动 `world-object`、`camera` 两个自有 Unity 2022.3.62f2 场景。拖动位移约 1.62 个单位、转动约 16.20°；同尺寸切场景拒绝旧截图；取消、失焦、切窗口、改尺寸、退出均通过。两场景在玩家已接到按下后注入 6 秒帧停顿，任务均返回 `job_timeout`，保留 `inputDispatched: true` 和 `released: true`，独立统计虚拟设备数均为 0。两个测试实例均已关闭。证据：`.tmp/watch-both-assisted.uF0Mji/runtime/run-j88k5l9f`。P0–P3 到此满足本机交付门槛；未动用户工程、未提交或发布。

手势夹具复跑命令（只验证“玩家收到输入”，不是 CLI 功能验收）：

```bash
uv run --project src/unityctl --locked --no-dev python scripts/run-unity-smoke.py \
  pointer-input-probe --pointer-backend input-system --pointer-input-mode input-system
uv run --project src/unityctl --locked --no-dev python scripts/run-unity-smoke.py agent-speed
```
