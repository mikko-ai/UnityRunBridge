# Unity 2022.3 实时视觉与连续手势闭环实施计划

日期：2026-12-01。起点：`main` 的 `3fd35cf`（正式 `v0.7.2`）。当前验收状态见下表，历史尝试见末尾。仅使用仓库自有夹具；不启动真实游戏，不升级全局依赖，不提交或发布。

## 目标与范围

- 在 **Unity 2022.3.62f2 的编辑器主 Game View** 跑通：「进关前就绪 → 捕获新渲染帧 → 本地识别 → 真实玩家输入 → 游戏响应 → Watch 同步显示」。Agent 负责准备和验收，不参与逐帧决策；不调用额外模型。
- 当前试玩的截图完成间隔中位数为 36.6 秒，单次 `snapshot` 中位约 565 ms，第一次尝试拖动前已经是失败画面；两次手势尝试均未派发。它是问题证据，不是算法测速。方案选型另有本地调研稿（`gh-research/`，不随本次产品变更提交）。
- 首版只做 **可选 OpenCV Headless 4.x 进程、单指针、未锁定绝对坐标、现有 Input System 后端**。Both 仅在游戏实际消费新 Input System 时有效；Legacy 不支持。不把特定关卡逻辑、UI、账号、模板或第三方游戏插件写进核心。
- 保留已有 `snapshot`、一次性 `game-view-gesture run`、历史 Watch、Scenario、UTF、Midscene。默认 CLI 不增加第三方依赖。完整视频录像、远程观看、无焦点输入、模型推理、通关策略均不在首版。

## 执行顺序与放行条件

| 阶段 | 解决的问题 | 用什么证据放行 | 当前状态 |
| --- | --- | --- | --- |
| P0 · 取帧 | Agent 看到的还是不是当前画面？ | 两个 Game View 的可见序号、源帧标记与有效采样率；异常不复用旧画面。 | 两夹具前台取帧门禁通过。 |
| P1 · 一次真实拖动 | 能否进关前就绪，看到提示后及时操作，让游戏确实响应？ | 识别命中、玩家消费、位移、释放相互对应；单样本链路耗时在门限内。 | 自有 world-object 夹具单次真拖动门禁已通过；一次提前停止也已记录，不代表整体成功率。 |
| P2 · 连续反馈 | 目标动态变化时能否边看边调整，并在异常时停止？ | 随机反转时持续修正而非重播；所有权冲突、丢目标、过期帧和停顿等负例无残留。 | 最后一版热路径优化后，两个夹具在同一轮通过真拖动、反转与松手。稳定性由 P3 多样本验证。 |
| P3 · Watch 与回归 | 人看到的画面是否与动作同源，提速是否可重复？ | 同会话按帧关联预览与证据；两夹具分组实测，补兼容性和可安装产物验证。 | 两景打包版 Watch、各自四组性能门禁与按住时真实域重载已验证；原双场景批次保留一次竖屏失败，后续竖屏单独复测通过，见末尾证据。 |

**若 P1 或后续基准再报 `pointer_device_changed`：** 记录设备取得和失去所有权、首次按下排队、实际输入消费的时点，区分外部指针接管与虚拟设备初始化竞争。前者应当安全中止，作为负例保留；后者才修设备生命周期，并验证真实指针仍可接管。玩家侧只承认提示之后、与本次动作关联的输入，不能拿提示之前的点击或位移补足断言；不要放宽焦点、帧龄或所有权检查。

## P0 — 先验证读到的是新渲染画面

**入口：** [GameViewSurface](../../../packages/com.mk.unity-agent-bridge/Editor/Core/GameViewSurface.cs)、[CaptureController](../../../packages/com.mk.unity-agent-bridge/Editor/Features/Capture/CaptureController.cs)、[本机 smoke](../../../scripts/run-unity-smoke.py)。

- [ ] 扩展两种现有前台夹具：A「短时可见信号 → 拖动世界物体」；B「镜头运动中目标移动 → 根据新观测持续修正」。夹具记录独立真值：渲染可见序号、提示出现、输入消费、游戏位移/角度、指针释放。检测进程不得读取这些真值；仅测试分析端使用。B 随机改变方向/时机，防止预录轨迹也能通过。
- [ ] 从主 Game View 表面预降采样，再异步读回；对有界在途请求复用缓冲，发布按源帧序号递增。标注图像来源、采样单调时间、会话/视口代次、参考几何与有效像素映射。不采用「HTTP 到达」或「GPU 回调完成」作为采样时刻。
- [ ] 用可见序号和独立真值核对帧的内容确实持续前进；`Time.frameCount` 增长不能独立证明 Game View 更新。切到别的标签、同尺寸切场景、停帧、读回乱序、退出/重载时禁止把旧像素重新发成新帧。用非对称可见标记验证横/竖屏与坐标方向。缺少可信来源或异步读回能力时报告不可用，不自动改截桌面、单 Camera 或用阻塞重采样冒充。
- [ ] 录制基线：先跑旧 `snapshot`，再跑仅采样。量采样有效帧率、帧年龄、读回/发布延迟、丢帧、主线程/玩家帧时间和内存。以同机预热的约 60 FPS 夹具为第一轮参考，有效采样约 20 FPS；只有剩余时延预算足以进入控制闭环，才继续。性能不达标先调分辨率、采样或传输，不能加长旧帧有效期掩盖问题。

## P1 — 做最小纵向闭环：新帧进，本地识别出，真实拖动生效

**入口：** [BridgeModules](../../../packages/com.mk.unity-agent-bridge/Editor/Features/BridgeModules.cs)、[GameViewGestureRunner](../../../packages/com.mk.unity-agent-bridge/Editor/Features/Interaction/GameViewGestureRunner.cs)、[CLI 客户端](../../../src/unityctl/unityctl/client.py)。

- [ ] 给既有回环认证 Bridge 增加版本化「最新帧」试验接口。原型使用有界内存的低分辨率二进制图像与元数据，由常驻本地进程消费；慢客户端只跳过帧，不排队补读，不逐帧写 PNG、不在 Unity 主线程等待网络或 CV。优先使用现有传输；若实测该路径占用主循环，再拆数据通道。使用显式项目授权、会话作用域与资源上限；旧权限禁止 Agent 读图时不得绕过。试验停止后清空帧，默认不存储连续画面。
- [ ] 视觉实验插件放独立环境，锁定 4.x wheel 与 NumPy，验收目标系统的实际安装；默认 CLI/UPM 安装不依赖它。先做 ROI（局部区域）模板匹配和一个小型位置跟踪器。只输出 `frameId`、归一化位置、分数、是否可用；模板、阈值与测试策略是使用方显式配置。低置信、歧义或目标丢失不输出可执行动作。
- [ ] 先完成夹具 A：在触发计时入口前确认主 Game View、帧更新、输入后端和唯一执行者就绪；用已授权入口触发。首次看到开场信号才启动一段有界的真实拖动。绑定该动作到实际用于判断的帧，在 Bridge 接受与玩家派发处检查会话、场景、视口和帧年龄；看到新帧不自动给旧决定换凭据。
- [ ] 首次验证至少留下「视觉命中 → 计划提交 → Unity 真实消费 → 物体位移 → 指针释放」五类独立证据。无前台或看不到目标，就输出明确的能力/就绪错误；不点「继续」再等待人工切焦点；不退回普通点击或 UGUI 拖拽。

## P2 — 连续反馈、焦点和异常收尾

- [ ] 完成夹具 B。新增显式、有界的按住／更新／释放控制，复用现有虚拟指针及守卫；每个玩家帧最多消费一个当前目标，后来的更新覆盖尚未消费的旧移动，释放和取消不排在移动之后。保持跨静态手势与新模式的单一输入所有权；Bridge 签发的帧引用不等于控制许可，拒绝伪造、重复、乱序、越界和其他会话命令。保留原一次性手势 API，不让预览刷新作废其截图凭据。
- [ ] 控制许可须有过期时间、最长保持时间和取消；Bridge 用自己的单调时钟检查新鲜度，不能信任调用方提供的时间戳。程序退出、丢目标、断流、失焦、换视口/场景、Play Mode 退出、重载或超期时尽早释放并销毁设备；如果 Unity 主线程停顿，在恢复可执行的首个安全时点先清理再允许任何新操作。新鲜度初值建议 100 ms，基准后再确认；必须统计拒绝与漏触发。
- [ ] 保持主 Game View 前台及焦点检查。可试「Unity 已在前台时，经主动授权让主 Game 标签聚焦一次」，不自动把后台应用抢到前台、不反复抢焦点、不发系统鼠标事件。无法获得焦点时 `not_ready`，保留原安全边界。
- [ ] 回归正常跟随、方向反转、短暂遮挡后停止、过期帧、同尺寸场景改变、重放/并发拒绝、断流、帧停顿、失焦、取消及退出；检查游戏侧不再收到 held/move 与虚拟设备计数归零。对象确实对输入有反应，不以 `accepted` 或 `inputDispatched` 代替。

**P2 拆成三个可独立验证的交付点：**

1. **输入契约和生命周期。** 一个控制租约只持有一个虚拟指针；`begin` 和 `update` 必须携带真实且未用的帧引用，分别核验接收时和派发时的帧龄；`release`／取消不要求新帧，避免失去画面时无法松手。旧手势、UGUI 手势与连续控制共用互斥边界。先用可控时钟和假设备验证只消费最新更新、过期后不补发、清理可重复执行。
2. **常驻 worker 与真实玩家回执。** worker 在关卡开始前就绪，只根据最新像素更新归一化目标。自有 camera 夹具用测试种子改变运动方向与时点；观察端独立记录每次反转后的游戏旋转方向与耗时，worker 不得读取。再用 world-object 夹具覆盖输入绑定，不以单个场景的通过定义工具规格。
3. **前台负例与清理。** 针对连续控制验证失焦、外部设备接管、同尺寸换场景、断流、帧停顿、释放及 Play Mode 退出。对于仍可执行的帧，验证真实松手消费；对于无法消费释放的场景，验证设备已移除、无 held/move 和旧命令复活。两者分开记录，不把移除设备写成已收到松手事件。

前台复跑：令 `VISION_PY` 指向隔离 OpenCV 环境的 Python（依赖见 `examples/realtime-vision/requirements.txt`），保持自有夹具的主 Game 标签聚焦，依次运行：

```bash
export UNITY_BIN="/Applications/Unity/Hub/Editor/2022.3.62f2/Unity.app/Contents/MacOS/Unity"
uv run --project src/unityctl --locked --no-dev python scripts/run-unity-smoke.py \
  realtime-vision-p2 --vision-python "$VISION_PY" --pointer-macos-launch-services
uv run --project src/unityctl --locked --no-dev python scripts/run-unity-smoke.py \
  realtime-vision-guards --pointer-macos-launch-services
uv run --project src/unityctl --locked --no-dev python scripts/run-unity-smoke.py \
  realtime-vision-occlusion --vision-python "$VISION_PY" --pointer-macos-launch-services
```

## P3 — Watch、验收与交付

**入口：** [Watch 服务](../../../src/unityctl/unityctl/watch.py)、[Watch UI](../../../src/unityctl/unityctl/watch_assets/watch.js)、[运行事件](../../../src/unityctl/unityctl/run_events.py)、[内置 Skill](../../../src/unityctl/unityctl/skill_assets/unityctl/SKILL.md)。

- [ ] 同一会话专属 Watch 分开显示「实时预览」「步骤证据/历史回放」。展示帧更新时间、过期/无画面、动作理由（规则和观测）、派发与游戏结果。操作标记按帧 ID 对齐；没有对应帧就只记时间线。浏览器仍只读回环，不能取得写凭据；连接太慢或断开不影响控制。观看者把浏览器切到前台导致 Unity 失焦时，控制仍须立即退出。默认只保留少量明确授权的证据，不保存整场视频。
- [ ] 两个仓库夹具逐个前台运行，在同硬件、固定分辨率/输入后端和分组种子下交替比较：A 旧逐步路径；B 仅实时帧流、不启用本地控制；C 实时帧流 + 本地 OpenCV 控制。另测 C 的 Watch 开/关；B 未执行动作时标未执行，不能算零延迟。每夹具每组至少 50 个目标窗口；明确记录冷启动与前台环境，不拿 18 张历史截图计算跟踪准确率。
- [ ] 交付门禁（建议的原型指标，不是现在的成绩）：预热约 60 FPS 环境下有效采样约 20 FPS，采样到玩家**观察到首个对应输入**的 P95 ≤150 ms；尽量使用同一 Unity 单调时钟关联帧采样、玩家消费和游戏反馈；记录提示出现到游戏响应的完整时延和按时命中率（各夹具 ≥95%）。首版以本机基线为准，建议玩家帧时间 P95 退化不超过 10%。报告 P50/P95、漏触发／误触发、拒绝、状态变化、释放及资源开销；性能分位数仅基于能匹配的样本，超时/丢失独立计入分母并标注。负例零非预期输入、零残留控制；游戏与 Watch 帧的来源必须可核对。锁屏、失焦或设备不支持不能填为通过。
- [ ] 用 Python/Node 协议与 Watch 回归先挡住错误，再跑现有 `pointer-input-probe`（`production`、Input System-only 与 Both）、九配置、本机 smoke 与隔离 CLI/UPM 分发；新实时夹具加入 `run-unity-smoke.py` 后给出可复跑命令及证据目录。旧版本、单张截图、四类记录和 Midscene 无模型检查不能退化。不恢复远端自托管 Unity CI。
- [ ] 更新 `doctor` 的能力预检、CLI 使用说明、Watch 说明、交接和 Skill，引导 Agent 在稳定菜单继续用索引/Scenario，动态段先预检并交给本地控制。真项目 `u3dclient` 另获授权才补充回归；不改、不提交、不推送该测试工程。若本轮公开新增能力，按发布批次建议 **0.8.0**，候选升版、提交和发布另行确认。

实现上先隔离 Watch 读流与控制流：预览只借用已存在的同会话 RGBA 帧，不开启新采样、不签发帧引用、不重置控制超时；预览和控制各有独立的有界传输槽，浏览器只经 Watch 读端看图，拿不到 Bridge 令牌。实时坐标只与同会话、同代次、同帧号且确认已派发的记录配对；播放器是否真的响应要看独立游戏证据，没有证据就明确显示「未验证」。预览与历史回放的状态分开，不把最后一帧当成还在运行。

前台 Watch、脚本重载和双场景基准复跑命令（Unity 保持主 Game 标签前台；`VISION_PY` 仍为独立 OpenCV 环境）：

```bash
uv run --project src/unityctl --locked --no-dev python scripts/run-unity-smoke.py \
  realtime-vision-watch --vision-python "$VISION_PY" --pointer-macos-launch-services
uv run --project src/unityctl --locked --no-dev python scripts/run-unity-smoke.py \
  realtime-vision-reload --pointer-macos-launch-services
PYTHONPATH="$PWD/src/unityctl" "$VISION_PY" scripts/run-unity-smoke.py \
  realtime-vision-benchmark --benchmark-trials 50 --pointer-macos-launch-services
```

基准保留每窗独立的 Unity 渲染与玩家输入真值、配对前后原始记录、预览回执和汇总。A 固定为「单张 PNG → 确定性本地决策 → 一次正式手势」，是旧逐步路径的延迟下界，不虚构模型耗时；B 不派发。C 的两组只差实时 Watch HTTP 观察；浏览器自身绘制另由前台与浏览器验证。按组轮换顺序，使用同一批固定种子；记录冷启动/预热、每窗是否真实执行、帧时间和窗口两端内存采样。小于 50 的分段只用于排障，汇总器不会通过。

## 何时比较替代方案

- 若采样/派发已经超出预算，先修链路；换算法、放宽焦点或提高允许帧龄都不是过关标准。
- 若链路及时但固定模板质量不足，在同一段带真值连续帧上试 scikit-image；已知初始目标但跟踪不稳再试 VitTrack；只有目标需要跨外观或遮挡重新识别时才另开 LiteRT 小检测器实验。用误触发、漏检、失锁恢复时间、端到端响应时限同判，不能凭 Star 或库单项 FPS 择优。
- 状态探针只可作为获准工程的可选观测；不得直接写位置或调用玩法代码替代真实输入。

## 实施记录 · 2026-12-02

- P0 在进行：新增内部 Game View 异步采样原型（渲染循环后段、有界两槽、按场景/视图代次丢弃过期回调），未开放公开路由。新增两个自有场景的可见序号、非对称画面标记、移动提示及前后台采样基准入口 `realtime-vision-p0`。
- 复跑（macOS 前台交互桌面；仅打开本工具生成的自有夹具）：

  ```bash
  export UNITY_BIN="/Applications/Unity/Hub/Editor/2022.3.62f2/Unity.app/Contents/MacOS/Unity"
  uv run --project src/unityctl --locked --no-dev python scripts/run-unity-smoke.py \
    realtime-vision-p0 --pointer-macos-launch-services --pointer-focus-timeout 300
  ```

- 正式 Python 回归 567 项、现有 Watch Node 回归 7 项通过。Unity 已编译自有 world-object 工程并进入 Play Mode，首次运行仍被 `game_view_application_background` 拒绝；第二次通过 macOS Launch Services 启动；检查发现本机桌面处于锁屏状态，仍在等待前台，尚未获得连续采样结果。P0 不算通过，P1–P3 未开工。未运行用户工程，未升版、提交或发布。

- 第二次前台运行最终超时退出，错误仍为 `game_view_application_background`；复查锁屏标志为 `Yes`，没有可用的 Game View 样本。
- 不依赖前台的 P0 回归已完成：Unity 2022.3.62f2 NoUGUI EditMode 共 337 通过、0 失败、5 跳过；其中新增采样器契约 10 项全部通过（插入/卸载顺序、拒绝缺失或重复钩子、过期/乱序/上一代帧拒绝、EditMode 不可用）。证据：`.tmp/realtime-vision-editmode.Pv9XjK/results.xml`。
- 新增前台异常验收：同尺寸切场景、失焦、暂停、主线程停顿和停止后不得复用旧画面；增加采样前后内存对照。最新版夹具已在独立自有工程验证批量编译退出 0（`.tmp/realtime-vision-compile.Mg4aTO/compile.log`），这些前台断言及性能指标仍未实测，不计为通过。

- 在 Apple M3 Pro / Metal 上用非对称离屏纹理实测异步读回：缩放后的 RGBA 行方向和通道与原截图路径一致，并补了上下行转换测试。NoUGUI 回归更新为 339 通过、0 失败、5 跳过；采样相关 12 项全部通过（`.tmp/realtime-vision-gpu.yX1H4L/results.xml`）。这不是主 Game View 的实时有效帧率或帧龄验收。连续三轮确认桌面锁屏；解锁后保持原焦点守卫，运行两个前台夹具，再按阶段门禁继续 P1–P3。

- 恢复执行后首次拿到前台主 Game View 像素：world-object 有 36 帧，画面序号严格前进、方向正确，持续可采样的 1.75 秒内约 20 FPS，读回 P95 33.80 ms；整段 5 秒只得 7.20 FPS，未过门禁。可见序号比当次采样钩子的玩家计数少 1，本轮已改为以前一个有效渲染边界保守标记来源时间，并新增在焦点中断时拒绝将计时试验报为通过。原始证据：`.tmp/realtime-vision-p0.jl3M9h/run-17gw9jir/world-object/`。


- 已完成两场景 P0 前台取帧门禁（`.tmp/realtime-vision-p0.2Uib4Z/run-k13lpw6k/`）。两组各 99 帧，帧像素中的可见序号与标记的源帧逐帧吻合（偏差 0），无遮挡焦点切换，画面方向通过；world-object（480×640）/camera（640×480）有效 FPS 19.80/19.80，源边界到发布 P95 50.58/50.62 ms；玩家帧时间 P95 17.74/17.75 ms，对照 19.09/17.68 ms。两场景同尺寸切场景、失焦、暂停、停顿与停止清理均通过。P0 的输入消费与提示真值还将在 P1/P2 接入实际识别派发后复核，不把本次采样结果当作拖动成功。
- 开始 P1：实现显式启用、沿用截图权限、绑定现有会话的回环二进制帧路由及 Python 严格解码器。下一步要取得协议实测，然后连接可选 OpenCV 识别、一次受帧龄保护的真实拖动与独立玩家消费证据。
- P1 已接入：开关默认关闭；服务端签发的帧引用仅可用一次，首次派发前复核帧龄（100 ms）、会话、视口和权限。沿用现有 Input System 与焦点守卫，未改旧截图格式。新增独立 OpenCV 4.13.0.92 / NumPy 2.2.6 可选环境、模板检测与单次有界真实拖动，fixture 会在 worker 报就绪后才显示短时提示，并用独立玩家时钟验证按下、位移和释放。Python 线协议 16 项、隔离 OpenCV 2 项通过；Unity NoUGUI EditMode 341 通过、0 失败、5 跳过（`.tmp/realtime-vision-p1-editmode-active` 指向本次 XML 目录）。
- P1 前台验证尚未取得像素和输入回执：二进制隔离测试进 Play Mode 后 `game_view_application_background`，再次确认桌面已锁屏；进程已正常超时退出。解锁后先跑 `realtime-vision-wire`，再用已装 OpenCV 的独立 Python 运行 `realtime-vision-p1 --vision-python <venv>/bin/python`。P2、P3 仍未开工。

- P1 新增回归证据：实际 Unity HttpListener 在故意阻塞二进制帧写入时仍响应控制请求，并拒绝排队第二帧；帧授权拒绝重放、倒序、错视口/错租约、过期帧，重建同 ID 会话也不会继承租约。Unity 2022.3 NoUGUI 共 349 通过、0 失败、5 跳过（`.tmp/realtime-vision-p1-safety.kidZIN/results.xml`）。
- 独立 OpenCV worker 的 4 项通过（图像真值与本机回环模拟：有效提示只发一次、无提示不发、关闭流）；默认 Python 回归 583 项通过。P1 夹具批量编译退出 0（`.tmp/realtime-vision-compile.Mg4aTO/p1-compile.log`）。这些不是前台 Game View 真拖动，当前 Mac 仍锁屏，未跨过 P1 门禁。

- 复查前台验收：自本次恢复后连续三轮在 P1 门禁处确认 Mac 锁屏，没有有效的实时帧传输或玩家输入产物。到场解锁后保持自有 Unity Game 标签前台，先复跑真实帧传输，再验证一次真实拖动；此时不开始 P2/P3，也不改变焦点防护。

- 解锁后，P1 第一次复跑收到真实 Game View 帧并识别提示，但任务以 `pointer_device_changed` 中断，只排队了第一个轨迹点，最终设备已移除。夹具此前记录的按下早于提示，不能归因于该任务；本次失败的设备切换原因尚未确定。证据：`.tmp/realtime-vision-p1.pF0sU3/run-z_ng9iut/world-object/`。
- 同一实现、同一自有夹具第二次复跑通过 P1：480×640 Game View、OpenCV 帧 #3 命中、玩家实际消费 1 次按下 / 19 次移动 / 1 次松开，世界物体横移 1.54 单位，最终无持有或残留虚拟设备。源帧采样到玩家消费 83.07 ms，提示到消费 115.39 ms，分别通过单样本 150 / 200 ms 门限。证据：`.tmp/realtime-vision-p1.ho6RWI/run-8v7_iwca/world-object/vision-action-report.json`，同目录 `vision-worker.jsonl` 与会话内 `game-view-gestures.jsonl`。这不代表 P95、连续追踪或真实游戏已通过；下一阶段是 P2。

- P2 已接入前台连续控制和无模型 OpenCV worker。连续路径占用旧手势/UGUI 的同一输入所有权，每个玩家帧最多派发一个最新坐标，放手丢弃待处理移动。派发钩子在 Unity 2022.3 的 `PreUpdate.NewInputUpdate` 之前（[Unity 2022.3 参考源码](https://github.com/Unity-Technologies/UnityCsReference/blob/2022.3/Runtime/Export/PlayerLoop/PlayerLoop.bindings.cs)）；主线程恢复后先查停顿和时效。160 ms 无观察主动撤销，最长保持 30 秒。正常结束单独记录松手已排队与设备移除，异常移除不冒充游戏消费过松手。
- P2 第一轮前台收到了真实移动与一次方向反转，但分别出现失焦以及到派发点帧已过期，两次都未完成 2.75 秒连续手势。诊断目录：`.tmp/realtime-vision-p2.ZBWDqw/`、`.tmp/realtime-vision-p2.znhSJ3/`、`.tmp/realtime-vision-p2.YTWX0y/`。无须放宽标准：控制读帧预留 25 ms 的处理余量，Unity 始终复核原 100 ms 上限；按住期间仅丢弃过期移动，不执行、不重放，没收到可用观察则由 watchdog 结束。
- 故障夹具首轮在真实按下后验证了重放拒绝、并发拒绝、无观察超时、主线程停顿、Game 标签失焦、同尺寸切场景、主动取消均未收到额外移动，设备计数为零；过期和错误租约在按下前也被拒绝。随后断流用例起手收到旧帧，未执行断流与退出 Play Mode 断言。保留部分结果 `.tmp/realtime-vision-guards.PxjX8l/run-namibcam/world-object/vision-guards-report.json`，完整回归未通过。
- P2 两种布局均已有真实持续追踪证据：竖屏 Input System 执行了真实按下、54 次移动、4 次反向与松手（帧到输入 65.22 ms，`.tmp/realtime-vision-p2.SOplGo/run-oscmnbev/world-object/vision-track-report.json`）；横屏 Both 实际执行了真实按下、53 次移动、4 次反向与松手（帧到输入 68.72 ms，首个正确方向反馈各在 132–134 ms 内）。横屏旧验证器错误地把「第一响应」与「第二次确认」都计入 200 ms，导致一次 201.75 ms 的确认报错；根据同次原始玩家输入、视觉提示和设备记录分开核对，审计文件 `.tmp/realtime-vision-p2.SOplGo/run-oscmnbev/camera/vision-track-offline-audit.json`。之后横屏另有一次无可用观察超时并撤销输入，不能拿单份成功报告宣称稳定成功率。
- 前台完整通过 10 项安全检查（过期及错误租约拒绝、重放与并发、无观察、停顿、失焦、同尺寸切场景、设备接管、主动取消、断流、退出 Play Mode；同一条目可覆盖多个拒绝分支）。证据：`.tmp/realtime-vision-guards.hOYhWL/run-5x39lhti/world-object/vision-guards-report.json`。遮挡用例由玩家实际消费松手；重现目标后没有再次按下，`.tmp/realtime-vision-occlusion.ctD91R/run-hx7lvp10/world-object/vision-occlusion-report.json`。没有自动转为普通点击。
- P2 隔离 OpenCV 6 项、Python 585 项、Unity NoUGUI/Input System EditMode 368 通过 / 0 失败 / 7 跳过。连续仅对动态 Input System 后端开放，Fixed/Manual 明确不支持。后续又去掉了热路径上重复的视口与配置读取、增加被动计时收集；控制读帧预留 10 ms（之前试过 25 ms），接受和派发仍执行原 100 ms 硬门限，没有放宽。当前桌面重新锁屏，这个最后优化版本尚无新的双场景前台样本，将在下一次本机前台回归中复测。
- 桌面恢复后，最后优化版同一轮两场景均以退出码 0 完成：world-object（Input System-only）首指针输入帧龄 69.58 ms，响应了 4 次反转；camera（Both）67.35 ms、3 次反转；两场景均由游戏消费松手且虚拟指针归零。两个被动采样报告各收集 68 个帧，源边界到发布 P95 52.13 / 55.51 ms，未观察到读回错误或采样槽丢帧。证据：`.tmp/realtime-vision-p2.mY28Hp/run-6vbtxv0o/`；优化后 EditMode 仍为 368 通过、7 跳过（`.tmp/realtime-vision-p2-editmode.34uyVb/results.xml`）。未测 P3 的对比样本、控制端到端分位和 Watch 开/关开销。
- 同一最终实现再跑安全与遮挡：10 项安全检查通过（`.tmp/realtime-vision-guards.QyeJOH/run-5egjqqei/world-object/vision-guards-report.json`）；遮挡触发实际松手，目标重现未二次按下（`.tmp/realtime-vision-occlusion.uS2rwC/run-nus2f7ha/world-object/vision-occlusion-report.json`）。运行中触发脚本重载的专门前台回归尚未做，纳入后续收尾，不从取消或退出 Play Mode 推断重载通过。

### P3 进度

- 增加会话固定的只读预览，控制与预览的网络写槽各自有界；观察请求不创建采样、不发放控制凭据、不保活控制。页面分开显示实时画面、已存步骤回放、可选的连续动作历史。画面过期自动清空，只有确认入队、同代次同帧的落点才叠加；输入层证据不会被写成游戏断言。
- `doctor --realtime-vision` 只读核验就绪；`vision run --watch` 输出本次 URL 与 `vision_ready`，仅认领自己的空闲 Bridge 会话；`--record-evidence` 明确授权才保存最近 24 条元数据。CLI、文档和内置 Skill 已接入，未改默认 Watch 行为、全局安装或版本。
- 本机无界面 Chrome 用模拟 Bridge 验证实际 RGBA 像素、中文动作列表、失焦清空实时画面、历史仍可见。证据 `.tmp/realtime-watch-browser.tfj2H9/`，不等于 Unity 前台端到端。Unity NoUGUI/Input System 已验证慢预览与慢控制各自只占本路一个写槽、另一路仍可送达（`.tmp/realtime-vision-p3-editmode.4CEreT/results.xml`）。最新 Python 主回归 596 项通过、Watch Node 9 项通过、隔离 OpenCV 6 项通过；后续新增基准汇总的 3 个测试单独通过。
- 新增 `realtime-vision-watch` 前台 smoke，核对 Watch 像素里的可见帧计数和方向、控制帧身份、停止后不显示旧实时画面、保留的历史元数据。复跑方式同 P2，只替换为 `realtime-vision-watch`；本轮桌面锁屏，此用例未启动。两夹具各组 50 个窗口尚未采集：目前只有检查分组、时延匹配、漏触发、玩家帧时间和安全收尾的汇总器 `scripts/report-realtime-vision-benchmark.py`，不能把汇总器的合成单测当成性能证据。
- Unity 2022.3 的 9 个本机 EditMode 配置均无失败，合计 3681 项通过、51 项跳过（`.tmp/realtime-vision-p3-regression.o6JWJu/matrix.log` 和 `results/`）。本地离线打包的 CLI / UPM 已在独立环境运行 `delivery`：旧 Watch 通过与预期失败场景、Agent 坐标操作及回看、UTF EditMode/PlayMode 和四类运行记录兼容，Midscene 无模型适配器 17 项通过。证据 `.tmp/realtime-vision-p3-delivery.SP5H9E/`。这证明旧路径分发未退化，不代表前台实时链路验收或新版本发布。
- 新增实际采集入口 `realtime-vision-benchmark`：竖屏 Input System-only/横屏 Both 各执行旧逐步、纯帧流、本地连续控制、同控制加 Watch 四组，按种子轮换。采集器只从画面决定动作，汇总时才连接 Unity 的帧号、实际按下位置和对象/镜头变化；未匹配、漏触发、拒绝、未执行均保留，不当作零延迟。离线核对输入/时钟归因和汇总 6 项通过。Unity 2022.3 无图形 Play Mode 已实际产出独立窗口字段和玩家帧记录，但 `cueTick=0`，只用于证明夹具编译、序列化和原始度量收集；不是前台、不是性能样本（`.tmp/realtime-benchmark-compile.GrXTqB/bench-compile/vision-benchmark-window.json`）。
- 补上 `realtime-vision-reload` 专项：先观察真实玩家按下，再由自有夹具请求重载。必须在域重载回调实见指针仍按住，旧域/新域不同、之后虚拟指针为零，且旧帧读取和控制均被拒；不能把 watchdog 已提前撤销当成重载收尾已验证。调用 [Unity 2022.3 RequestScriptReload](https://docs.unity3d.com/2022.3/Documentation/ScriptReference/EditorUtility.RequestScriptReload.html)，不修改真实工程。当前桌面仍锁屏，前台 Watch、重载和 50 窗口对照均尚无实测数据。
- 加入实际旧版本对照：用本地正式 `v0.7.2` 标签归档 UPM（不是新工作区源码），在独立 Unity 2022.3 夹具里用候选 CLI 验证。实际读取的 Bridge 版本仍为 0.7.2，但 `doctor --realtime-vision` 因端点缺失明确拒绝；同一旧包的历史 Watch、坐标点击、UTF 与四类记录通过。证据 `.tmp/realtime-vision-old-compat.DYZhOe/`。本轮 Python 602 项、Watch Node 9 项通过（`.tmp/realtime-benchmark-regression.d5JOOD/`）。
- 解锁后的第一轮前台：竖屏 Watch 通过同源像素、历史和真实拖动，横屏已获取正确的 Watch 画面，但连续控制发生“无新观察”超时并移除了设备，横屏这轮不计通过。脚本重载请求在真实下压后送出，但未收到实际重载回调；本机 Unity 的 `ScriptCompilationDuringPlay=1` 为结束播放后重编译，暂时不擅改用户偏好。原始记录：`.tmp/realtime-p3-foreground.6fnyzB/`。
- 第一次双场景小样本找到了两个独立问题：基准把同一帧“画面绘制开始”和“提示绘制完成”的先后误判成不同帧，已改为核对精确提示帧号；横屏 Watch 同时发送时还出现真实帧过期。把 Watch 的请求入队和主线程取队列也分开，主路优先，Watch 最多一个在途读取；不改帧龄或看门狗阈值。继续测量时只读取出现在窗口尾部的帧，不派发。
- 改动后二景小样本共 24 窗口：12 次连续控制（含 Watch 开/关）均及时收到首个正确游戏响应及松手；旧逐步路径的输入帧龄样本 P95 约 570/572 ms，连续控制开/关 Watch 的小样本 P95 约 67–87 ms。样本数不足，且个别帧率、玩家帧时间项仍未过门槛，不能宣布达标。证据：`.tmp/realtime-p3-pilot.HCaHMB/`。随后启动每景每组 50 个窗口的完整前台对照。

### P3 收尾计划（2026-12-02）

**原始结果不可替换。** 完整对照原始材料位于 `.tmp/realtime-p3-full.ZMW1n2/run-bdo7suq8/`。竖屏四组各 50 窗口；本地控制、控制加 Watch 各 50/50 及时收到游戏响应，帧到玩家消费 P95 分别为 83.568 ms、83.497 ms，旧逐步路径匹配样本的 P95 为 585.424 ms。横屏在第 11 窗口中止，各组只有 10–11 窗口；控制加 Watch 在已采 11 窗口中 8 次及时响应、有效 14.43 FPS。中止附近有 `pointer_device_changed` 和应用切到后台，但更早的第 6 窗口已经有 `vision_control_observation_timeout`。另一次独立横屏 Watch smoke 明确出现 `vision_frame_stale`，未派发首个按下，虚拟设备已移除（`.tmp/realtime-p3-final-smoke.hNZfiY/watch/stdout.log`）。这些是不同的失败，不能都归因于失焦，也不能把只统计成功匹配样本的时延当成成功率。

| 顺序 | 工作 | 放行条件 |
| --- | --- | --- |
| 1 · 定位横屏瓶颈 | 复盘同帧的源渲染、GPU 读回与发布、控制取帧、OpenCV、指令验收、下一玩家帧消费；记录 Watch 读请求的并发、帧号缺口和设备所有权变化。横屏同一固定种子对照 Watch 开关，先做小样本；诊断仅记录有界元数据。 | 能区分采样断档、传输/调度耗时、检测失锁和输入接管；证据不足就标未知。不把外部指针接管误当成产品性能缺陷。 |
| 2 · 修实证问题 | GPU 或采样耗时则先调整采样/降采样；如果是预览和控制竞争，则进一步约束预览读取和复制成本；若确证设备初始化误判，再修所有权转换。不要同时换检测器或扩大范围。 | 横竖屏均可稳定跑完小样本；横屏 Watch 同源且停后清空；保持 100 ms 旧帧硬拒绝与 160 ms 无新观察安全撤销，失焦仍停，无输入残留。 |
| 3 · 正式复测 | 用同一候选实现、同一硬件、两个自有夹具和预声明种子，四组各跑满 50 窗口。改变候选实现后重测两景；若仅因环境中止，则重跑并单独留存中止批次，不从不同版本拼接。 | 按上文门禁验收；表中列出有效 FPS、P50/P95、按时响应分子/分母、误触发、拒绝和资源开销。Watch 有无两组都达标，首个玩家响应和设备清理分别核对。 |
| 4 · 补安全与交付 | 补实际域重载、前台 Input System-only / Both 指针回归、最新 Host 测试、九配置以及隔离 CLI/UPM 分发并再核对正式旧包。重载需要合适策略时先获准，不擅改全局配置，不能实际触发则如实留为未验证。 | 重载回调实见按住且清理后无旧控制复活；旧截图与四类记录、UTF、Midscene 无模型适配器均不退化。全部门禁完成后才汇总为 P3 通过；升版、提交、发布另行确认。 |

上述复测只用 Unity 2022.3 的仓库自有夹具，不以 `u3dclient` 的关卡是否通关验收通用能力。

- 分段诊断已接入：Bridge 使用同一单调时钟记录采样、发布、准备响应的时间点；Python 记录取帧请求、识别和控制请求各自的往返耗时，以及帧号间隔和拒绝。只进基准原始记录，不把两进程的绝对时钟相减，不写逐帧像素。时序字段可选，旧帧协议仍能读。
- 首轮带分段诊断的两景实测因前台变化而中止（`.tmp/realtime-p3-profile.vBx26k/run-9v09ol0m/`）。横屏中止前的首个有效目标样本：采样到发布约 50.7 ms，发布到 Bridge 准备响应约 1.3 ms，取帧请求往返 1.4 ms，OpenCV 约 2.2 ms，控制请求往返约 3.9 ms，实际首按帧龄 71.9 ms。这是一个样本，不能解释此前的过期或超时。较早的横屏失败窗口（`camera/benchmark-raw/0005-control-watch.json`）持续有玩家渲染帧；Watch 还看到了第 461 帧（读时 127 ms）及后续帧，控制最后一次接受的是第 460 帧。因此不是 Game View 完全停止渲染；该批没有分段时间，仍需复现以区分发布晚、控制读帧过滤和客户端调度。
- 既有 `pointer-input-probe production` 前台回归在 Input System-only、Both 两种配置均以退出码 0 结束（`.tmp/realtime-p3-final-smoke.hNZfiY/{input-system,both}/stdout.log`）；同一批的横屏实时 Watch smoke 仍是失败，不能用旧手势通过代替。
- 加入分段计时后的 Unity 2022.3 九配置复跑完成：3690 通过、0 失败、51 跳过，包含 27 次 Bridge 二进制通道测试（每配置三次）。证据 `.tmp/realtime-p3-latest-matrix.4p8fn4/`。Python 全量 605 项通过（随后新加的单夹具验收防漏单测也独立通过）。
- 可用 `--benchmark-fixture camera --benchmark-trials 8 --benchmark-offset 3` 单独复现横屏；默认仍跑两个夹具，单夹具即使各组 50 次也不能通过正式汇总。排障时另记 macOS 前台是否仍是目标 Unity 进程，不改变焦点或安全判定。
- 首次横屏定向排障收集到 25 个窗口后失焦中止（`.tmp/realtime-p3-camera-profile.v1QhFy/`）。其中一次 `pointer_device_changed` 出现在 Unity 尚未离开 macOS 前台时，说明设备所有权变化不能都归因于应用失焦。同批已识别帧中，Watch 关/开两组的采样到发布中位耗时 49.65/49.64 ms，发布到准备响应 8.52/7.79 ms，OpenCV 2.51/2.43 ms；部分样本和中位数不足以排除尾延迟。接下来同种子复跑，夹具仅记录外部鼠标状态事件和当前设备类别的切换时间，不采集坐标或按键，不改变正式输入守卫。
- 夹具新增设备诊断已通过 Unity 实际编译并写出记录（`.tmp/realtime-p3-camera-ownership.V7Ipxx/`）。但复跑约在目标 Unity 窗口成为前台后 1.25 秒，macOS 又切到其它进程；该窗口未派发输入，也没有外部鼠标事件，不能用来判断先前的指针切换。保留原始失败，待桌面能持续占用时再复跑；不启用重复抢焦点。
- 最新工作区的 wheel + UPM 已离线打包并用隔离安装复跑 `delivery`，退出码 0：旧 Watch 通过/预期失败、Agent 点击及历史、UTF EditMode/PlayMode、四类运行记录均验证，无模型 Midscene 适配器 17/17。证据 `.tmp/realtime-p3-latest-delivery.y5E8gj/`。另为实时 Watch 增加 `--upm` 测试入口：使用装有候选 wheel 和 OpenCV 的同一个隔离 Python 运行 smoke，worker 用 `-I`，不能偷读工作区 CLI 源码。此环境已确认能从 wheel 导入 worker；真实前台 Watch 尚未在该环境跑。
- 本地候选 wheel 搭配正式发布的旧 UPM 再跑 `delivery` 也以退出码 0 结束，保留旧 Watch、Agent、UTF 与四类记录（`.tmp/realtime-p3-latest-old-compat.bN0ggn/delivery.log`）。新增无界面 `realtime-vision-package-doctor --expect-realtime-bridge available|missing --upm ARCHIVE`，在启用实时模块的自有 Both 夹具里明确核验实际安装的端点。在两包的版本号同为 0.7.2 时，候选包仍正确识别为六端点齐全、Input System 可用但无 GPU 读回；旧包六端点缺失。两组均按预期通过（`.tmp/realtime-p3-headless-doctor.8bMjLA/`）。此前不带实时 opt-in 的候选夹具正确隐藏了这些端点，不是发行包漏打。
- `report-realtime-vision-benchmark.py --raw-diagnostics` 能从原始证据复算分段时间 P50/P95、终止原因和外部设备证据覆盖率，不改变正式门禁。现有横屏排障批次里两组各有 6 个控制窗口：Watch 关/开的采样到发布 P95 为 51.58/50.63 ms，OpenCV P95 为 3.19/3.42 ms，分别有 1/2 次指针所有权终止。原始批次没有设备来源字段，汇总不能证明由原生设备接管；这批样本也不能替代正式基准。
- 修复了打包环境容易遗漏的前置检查：`vision run` 在认领会话和输出 Watch 链接之前，用实际指定的隔离 Python 验证 worker、OpenCV 与 NumPy，一律不借用 `PYTHONPATH`；无依赖与导入超时有不同错误。用无 OpenCV 的本机 Python、装有候选 wheel 和 OpenCV 的隔离环境实测了拒绝/通过，回归确认依赖检查失败不会发 `session/start`、创建会话目录或启动 worker。此次未做前台测试，不把环境预检当成实际视觉闭环。
- 修正了基准验收对 Watch 的归因：某窗口「收到过画面」不等于「看到控制使用的同一来源」。每窗口须至少一张在窗口内的 Watch 画面能与控制帧按代次、帧号、采样时刻和画面中的玩家帧号精确匹配；源矛盾和读取错误不能通过。允许限频导致单帧跳过，不把跳帧或无交集当成匹配。用既有原始记录重算（单独写 `vision-benchmark-source-audit.json`，未替换原结果）：竖屏 50/50 窗口有交集、359 张匹配；首次横屏 10/11、60 张匹配，剩余一个窗口只收到 Watch 帧且发生指针所有权变化；横屏后续小样本 6/6、38 张匹配。没有修改测试阈值或重新占用前台，P3 性能和真实域重载仍待验收。
- 修正重载夹具的等待方式：从实际收到首次按下到回调开始之间，最多约 1.25 秒只用严格新帧维持原位置；回调、失焦、异常或到期后停止续租，到期主动撤销。不会让正常的 160 ms 观察看门狗与未开始的重载竞速，也不延期生产阈值。仍要求实际回调时存在已按下的指针、新旧域不同、旧控制被拒和零残留；4 项离线专项通过，尚未实测域重载。未改用户 Unity 偏好。
- 补查既有 Unity 玩家采样文件 `vision-pointer-ownership.jsonl`：横屏首次正式对照里两次设备所有权变化，玩家分别在最后一次派发后约 14/21 ms 读到原生鼠标为当前所有者。这是切换后的玩家采样，不是触发切换的原始鼠标事件；控制清理也会回到原设备，所以不能据此判断用户移动过鼠标。

### 恢复前台验收的条件

- 不占用前台的验收已完成：Unity 九配置、最新 Python 回归、打包与旧版兼容、无模型 Midscene、Watch 前端、Skill 资产和 26 个触发案例的离线校验。案例校验只验证资产与样例覆盖，不宣称实测 Agent 选技命中率。
- 双场景正式基准和打包版实时 Watch 需要解锁桌面，并给仓库自有 Unity 夹具一段持续前台时间；运行时不要切应用或操作鼠标。先复现横屏失去新观察/指针所有权的问题，再按既定门禁做完整对照，不能把上一次竖屏成绩拼成通过。
- 实际域重载需要另有可执行的条件：本机策略仍为播放结束后重编译。仅在用户明确同意后临时改变此项、测试后恢复，或者由用户提供具备相应策略的测试环境。未授权保持不变；这不妨碍先补完另外两项前台验收。

### 不占用前台的故障模拟与诊断

- 用本机临时 HTTP 服务模拟 Bridge，运行真实 OpenCV worker、帧协议客户端和只读 Watch 服务。覆盖没有新帧、帧在读取时已太旧、授予后派发前过期、慢预览、设备接管和取帧连接断开。慢预览等待独立控制请求推进，不凭单次耗时判断。模拟回执仅证明客户端不重放、不误认清理结果；不等同于 Unity 真实设备释放。
- 实际 Bridge 保留旧 `vision_no_new_frame` 结果；控制读取若看到一张比游标新的帧、但已超过控制取帧阈值，则附加 `control_frame_too_old` 原因而不签发引用。基准分别统计没有新帧、过期、回压。旧记录缺少该字段时标为未报告，不做追溯推断。
- `--raw-diagnostics` 输出失败种子、最后观察到的控制帧和 Watch 帧、最后排入输入队列的帧及终止原因。重算首次横屏原始证据：观察超时窗口最后派发第 460 帧，控制侧最后观察到第 461 帧，Watch 仍观察至第 474 帧；设备变化窗口最后派发第 840 帧，之后分别观察到第 841/843 帧。两组都是观察时序证据，不证明是哪项资源或设备事件触发失败。
- 本机 OpenCV/HTTP 共 9 项通过（含新增 3 个故障用例），Python 全量 615 项通过。最新 UPM 在 Unity 2022.3 无界面模式编译，加载了实时端点并正确报告无法取帧（`.tmp/realtime-p3-faults-headless.UiJ0Vr/doctor.log`）；没有占用前台或跑真实持续手势。

### 无界面 Edit Mode 真实域重载

- 用隔离 CLI 与已打包 UPM 在 Unity 2022.3.62f2 自有夹具执行 `realtime-vision-package-doctor --expect-realtime-bridge available --verify-domain-reload --upm ARCHIVE`。Unity 执行真实脚本域重载回调，域标记变化、Editor PID 不变；约 570 ms 内恢复 6 个实时端点、恢复已有普通会话并可正常结束。证据 `.tmp/realtime-p3-edit-domain-reload.ulDGQ5/run-ke3ms_zk/package-doctor/package-reload-report.json` 和同目录 `editor.log`。
- 工程鉴权 token 按现有设计保留，普通会话由 Unity SessionState 恢复。重载前后均没有有效实时流，并拒绝未签发的租约；无界面模式无法签发真正的实时帧或让游戏消费按住，因此本项**没有**验证旧真实流/帧引用在 Play Mode 重载后失效，也没有验证按住时释放。两项仍保留在前台测试。

### 2026-12-03 恢复前台测试

- 已获本轮前台授权，重建隔离 wheel/UPM 后依次执行打包版 Watch 与双场景正式基准（`.tmp/realtime-p3-approved-foreground.ins0zV/`）。打包 Watch 两景均未收到 worker 就绪事件，未触发测试目标；正式基准两景均在首个窗口判定不可用。被动 macOS 采样见到 Unity 成为前台后又切离，竖屏 Bridge 明确报告 `game_view_application_background`。此批次没有新的有效性能样本。下一轮 Watch 启动失败会单独记录 worker 退出状态、stderr 与 Bridge 的就绪判定，便于区分程序与窗口前台问题。
- 使用相同分发包复跑 Watch（`.tmp/realtime-p3-watch-retry.cUKNiy/run-s9ufbp1y/`）：竖屏通过，28 张同源预览、3 次方向反转，帧到实际首输入 67.31 ms，玩家消费松手、设备数归零，重置预览游标也未返回旧图。横屏收到 23 张同源预览、44 次输入入队后以 `pointer_device_changed` 中止并移除设备，没有验证正常松手。被动日志显示中止附近 macOS 前台从 Unity 转至 Firefox（`.tmp/realtime-p3-watch-retry.cUKNiy/foreground.log`），不据此推断是谁切换或是否存在更早的独立性能问题。待可稳定保持前台，再跑正式基准。
- 基准夹具启动会话和触发目标前，新增只读就绪窗口：连续约 1.5 秒确认主 Game View 可操作且没有其他输入执行者。抖动时只等待，不抢焦点；任一试次中断仍保留失败样本，不能自动重播。Python 基准相关 13 项通过；未用此改动伪报新的前台样本。
- Watch 夹具现在也在失焦、设备接管等失败退出后从零游标检查是否仍返回旧像素，且保留原始失败，不被清屏诊断覆盖。相关离线测试连同基准与重载夹具 19 项通过；旧版横屏失败报告没有此结果，仍需前台复验。
- 用户确认第二个前台窗口后，横屏打包版 Watch 通过：29 张同源预览、3 次实际反转、首输入帧龄 72.51 ms、实际松手、设备数归零、停止后无旧画面。随后同包完成双场景四组各 50 窗口（共 400）。横屏控制/加 Watch 及时响应 50/50、50/50，P95 83.77/82.62 ms，Watch 同源 50/50；竖屏 49/50、48/50，P95 70.62/83.99 ms，Watch 同源 49/50。两景各组均确认无残留设备或非预期输入；唯一汇总失败为 `world-object:control-watch:watch_frames_unverified`，没有降低门槛。竖屏三个控制拒绝均为 `pointer_device_changed`，夹具均在最后一次派发附近观察到原生鼠标事件和设备类型切换，macOS 前台仍为 Unity；记录不区分物理设备、系统或其他输入来源，不推断是谁操作。失败窗口里 Watch 收到 7 张窗内预览但没有窗内同源交集，保留失败。证据 `.tmp/realtime-p3-quiet-foreground.3l6ITv/`。本轮未运行 Play Mode 重载，偏好未改。
- 离线对账确认竖屏种子 `0017-control-watch` 中双方曾共见第 1447、1449 帧，但均在提示出现前；提示出现后控制最后派发第 1450 帧，Watch 下一次拿到的是第 1452 帧，不能拿窗口前的匹配补足。报告新增最后派发前后 100 ms 的输入设备事件时间线（仅类别与时间），不会修改命中率或同源门槛。
- 夹具下一次可区分原生事件「含移动」「有位置/增量字段但无移动」「事件不含移动字段」，只留类别和时间，不留坐标、增量数值或按键。这用于进一步区分接管附近的状态事件，不能识别事件来源，也不改变生产守卫。Unity 2022.3 无界面夹具实际编译通过（`.tmp/realtime-p3-motion-compile.lH4gR2/compile.log`），诊断报告 6 项测试通过，尚未获得使用此新字段的前台样本。
- 用户确认约 5 分钟只复测竖屏，不改设置。竖屏四组各 50 窗口（200 个）跑满：连续控制开关 Watch 均 50/50 及时响应，Watch 同源 50/50，P95 分别为 83.76/83.50 ms（关/开），无控制拒绝、无残留，竖屏全部门禁通过。单夹具汇总仅因未采集横屏而不通过，原双场景失败报告保留。证据 `.tmp/realtime-p3-world-retest.6ANIyk/run-l3pydri9/vision-benchmark-summary.json`。前后读到的重载偏好均为 1，未运行 Play Mode 域重载。
- 经用户单独同意临时调整播放中重编译偏好（实读 1 → 0 → 1），Play Mode 两次均发生真实域重载，且发出重载请求前游戏收到虚拟指针按下。第二轮独立确认：Bridge 重连、设备数归零、旧流读取和用旧帧发起的命令均被拒绝（`.tmp/realtime-p3-real-reload-reconnect.RI4uVd/run-phj2zq9c/world-object/vision-reload-report.json`）。但是夹具的重载前回调两次均只读到 0 个按住设备；可能是 Bridge 停止回调先于夹具观测，原始证据不能证明清理确由重载触发。保持此门禁失败；下次需要在设备实际移除入口采集原因与状态，不以域重载后零设备反推重载瞬间。第一轮原始证据 `.tmp/realtime-p3-real-reload.jxoMF3/`。结束后再次只读确认 Unity 偏好为原值 1。
- 最终重载复测通过（`.tmp/realtime-p3-player-removal.IRo7qO/run-fvezvtby/world-object/vision-reload-report.json`，进程退出码 0）。由夹具在玩家循环读到虚拟指针真实按下时订阅设备移除，而不是在 Editor 更新回调查找；同步移除事件确认旧域、最后一次消费状态仍为按住，且同时处在 Unity 的域重载回调与 Bridge 自身重载处理路径中。较晚的夹具回调依然读到零个按住，说明它不能作为重载前状态的证据。其后 Bridge 重连、设备归零、旧流读取及旧帧控制均被拒。Unity 偏好复核为原值 1；相关夹具 6 项离线回归通过。不修改生产守卫。
- 补测通过：夹具改在玩家实际消费按下时订阅该虚拟设备的移除事件，而不是在 Editor 回调按当前设备列表猜测。真实事件记录了同一旧域、最近一次玩家输入状态按住、Unity 正处于重载前回调、Bridge 的重载回调同步触发移除。随后确认 Bridge 恢复、虚拟指针零残留、旧实时流和旧帧控制命令明确被拒。此时较晚的夹具回调仍读到 0 个按住设备，与设备已经在它之前被移除一致。本次前台验收退出码 0，偏好恢复并复读为原值 1。证据 `.tmp/realtime-p3-player-removal.IRo7qO/run-fvezvtby/world-object/vision-reload-report.json`；相关离线夹具 6 项通过。

```bash
env -u PYTHONPATH "$PACKAGE_VENV/bin/python" scripts/run-unity-smoke.py \
  realtime-vision-watch --upm "$LOCAL_UPM" \
  --vision-python "$PACKAGE_VENV/bin/python" --pointer-macos-launch-services
```

### 0.8.0 候选验收汇总（2026-12-03）

| 项目 | 判定与证据 |
| --- | --- |
| P0：同源新帧 | 横竖主 Game View 均通过。证据 `.tmp/realtime-vision-p0.2Uib4Z/run-k13lpw6k/{world-object,camera}/render-sampling.json`。 |
| P1：识别到真实输入 | 真拖动、游戏位移及实际松手通过。证据 `.tmp/realtime-vision-p1.ho6RWI/run-8v7_iwca/world-object/vision-action-report.json`。 |
| P2：连续反馈与安全 | 两场景反向修正、10 项安全检查及遮挡通过；真实 Play Mode 重载在旧域按住状态下同步移除设备，随后拒绝旧凭据。原始记录见上。 |
| P3：实时 Watch | 横竖场景打包版前台观察均通过：核对同源帧、实际拖动与释放、停止后不返回旧画面。 |
| P3：性能 | **分批通过，不标记同一轮全绿。** 原 400 窗口批次横屏开/关 Watch 均 50/50 及时，竖屏 Watch 同源为 49/50（失败保留）；后续 200 窗口竖屏开/关 Watch 均 50/50 及时、同源 50/50。横屏和最新竖屏的控制输入帧龄 P95 均低于 84 ms。单场景报告没有横屏数据，不能代替双场景原始报告。 |

0.8.0 分发产物与已做双场景基准的本地候选包逐文件比对：UPM 只变更版本常量、包版本及变更日志，wheel 的 `unityctl/` 负载只变更 `__version__`。上述前台证据仍对应同一套产品行为，不将其宣称为 0.8.0 包重新跑过前台。候选回归使用本机无界面 Unity 和独立安装，不改全局环境。

拟提交范围：实时视觉 CLI/UPM、Watch、内置 Skill、Schema、仓库自有夹具和测试、文档，以及 CLI/UPM/锁文件的 0.8.0 版本变更。排除 `.tmp/` 中日志、截图、wheel/tarball，以及仅在本地留存的 `gh-research/`。建议提交类型 `feat:`；未获授权不提交、推送、打标签或发布。

本机候选回归 `.tmp/realtime-vision-candidate-08.sHvPSN/` 完成：版本门禁基线为 v0.7.2，0.8.0 同步通过；锁文件检查、wheel 隔离安装与 OpenCV worker 自检、UPM 内容与 Schema 校验均通过。实际 Unity 2022.3 无界面加载候选包时，CLI/Bridge 均为 0.8.0 且能发现实时端点；同一 CLI 对正式 v0.7.2 Bridge 明确报告该能力缺失。九配置 3690 通过、0 失败、51 跳过；Python 618、Watch 9、OpenCV/HTTP 9、无模型 Midscene 17、Skill 离线案例 26 均通过。当前可以按分批实测口径提交审阅；未跑新的前台流程、未生成同一批全绿报告、未执行 Git 写入或发布。
