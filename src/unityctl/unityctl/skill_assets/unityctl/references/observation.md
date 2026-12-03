# 实时监看与运行记录

所有命令从 Unity 项目根目录运行，或在命令前加 `unityctl --project PATH` 指定项目。

## 运行中看画面和步骤

1. **只把本次会话的专属 URL 当作本次监看链接。** `agent-run start` 返回 `sessionId` 和 `watchCommand`；在单独终端运行该命令（等同于 `unityctl watch --session-id ID`），等它输出 `scope: "session"` 的 URL，核对 ID 后打开。不要猜测离线服务的地址或沿用其他会话的 URL。
2. 运行 Scenario 时，可预先启动 `unityctl watch` 查看项目最近记录。另一个终端运行 `unityctl scenario run PATH --observe`，核对页面显示本次新会话后点「打开此会话专属页」；也可用当前 Watch 输出的 `sessionUrlTemplate` 将 `{sessionId}` 替换为已确认的本次 ID。不要把项目最近记录链接作为本次证据。未加 `--observe` 的普通 Scenario 不写 Watch 事件。
3. 画面按步骤刷新，不是视频。固定会话结束后可播放、暂停、拖进度、切换倍速或跳过长等待；回放只读，不重新执行 Unity 操作。URL 含随机本机访问凭据，不要转发端口、写到共享日志或对外分享。Ctrl+C 只关闭监看服务，不退出 Unity 或停止 Scenario。

截图、失败留图和点击标记受项目截图配置与配额限制。没有可用帧时，不要把步骤状态当作视觉证据。watch 目前不实时监看 UTF 或 Midscene；也不会自动捕获普通终端命令。

## 动态片段：用本地视觉闭环，不让 Agent 逐帧决策

1. 稳定菜单继续走 UI 索引 / Scenario。只有使用方提供了模板、ROI/阈值/时限配置、隔离 OpenCV Python，并明确允许 Game View 读图和真实指针，才执行 `unityctl doctor --realtime-vision`。能力缺失或未就绪就停，不改配置或放宽焦点；不让普通点击接管。
2. 隔离 Python 须安装支持实时视觉的 `unity-run-bridge` wheel 和 OpenCV 依赖。先进入 Unity 2022.3 Play Mode，保持主 Game View 前台聚焦。用 `unityctl vision run --vision-python PY --profile PROFILE --template IMAGE --watch` 开独立会话。收到 `vision_ready` 后再通过获准入口触发计时部分。出现 `vision_dependency_missing` 时停下并说明缺少独立环境依赖，不动其他会话或全局安装。

需要把手势前置检查放进 Watch 时，用 `agent-run step --session-id ID --why "检查主 Game View" -- game-view-gesture status`。若 Unity 已在前台但 Game 标签未聚焦，先核验 `POST game-view-gesture/focus`，并取得项目和操作者授权，再用记录内的 `game-view-gesture focus --confirm` 单次聚焦；之后重新运行 status、截图。后台、权限缺失或输入忙时停止，不擅改配置、不抢前台。
3. 把 `vision_watch` 这次真实输出的本地 URL 交给用户，也可用 `watch --session-id ID --realtime`；明确说明切走 Unity 的焦点会停止控制。只显示规则、指令和队列状态，不假装在展示内部推理。
4. 经许可可加 `--record-evidence` 保存最多 24 条动作元数据，不保存连续画面；运行后用 `historyCommand`。按下、拖动或释放入队不代表玩法通过；核对实际游戏响应。丢目标、失焦或关停后不得自动重放。

## 运行结束后查证据

- `unityctl runs list` 列出当前项目的 Agent、Scenario、UTF 和 Midscene 记录；可用 `--kind agent|scenario|utf|midscene` 和 `--limit N` 缩小范围。
- 从列表复制 `key`，执行 `unityctl runs show KEY`。外层 `ok: true` 只表示查询成功；验收必须看 `record.status`，再读失败步骤及其 `screenshot`、日志和报告路径。
- Midscene 的 `mode: offline` 是无模型回放，不代表模型已通过视觉验收。旧的孤立 HTML 如果没有运行元数据，不会自动入索引。

## 由当前 Agent 自己看图（可选）

如果当前 Agent 能看图且能执行 CLI，可以直接按 `interaction.md` 使用 `snapshot → 查看图片 → click-at → 再截图`，无需启动 Midscene 或配置额外的模型端点。读图片前遵守截图的 `agentImageAccess` 和项目的数据传输授权；命中定位可用 `hit-test` 辅助，不能确定时优先用 `hierarchy` 和确定性断言。不要把 Agent 的人工可读结论标成 Midscene `aiTap` / `aiAssert` 的通过结果。

用 `unityctl agent-run start --name NAME` 建立可监看的 Agent 会话。操作用 `unityctl agent-run step --session-id ID --why "公开的操作目的" -- COMMAND ...`，填入简短目的，不写内部推理。截图后，按真实 PNG 选点，点击命令额外加 `--frame 截图文件名`（放在 `--` 前面）。确定性验证可用 `--expect 'result="confirm"'` 比较实际 JSON 返回值。执行 `unityctl agent-run finish --session-id ID` 后，可以用 `watch --session-id ID` 回看；没有通过的结构化断言不算验收通过。

- `--expect` 读对象实际路径，例如 `node.text`，也可用从零开始的数组下标 `nodes.0.activeInHierarchy`。区别路径无效、值不匹配、查询结果不完整；`partial: true` 的 `matchedCount=0` 不代表不存在。
- `agent-run start --record-console` 可选采集 Unity Console；遇到其他活跃会话或旧 Bridge 会报告不可用，不抢占。查 `logs`、`errors` 或运行详情时，先看 `consoleCapture`，没有采集证据不宣称零错误。摘要中的未归因步骤间隔不等于模型用时。
- 如需记录非敏感测试输入，用 `agent-run step … -- input PATH --text-env ENV` 引用本机变量，记录只显示脱敏动作。采集 Console 的 Agent 会话不允许此操作，避免项目回调把输入原文写进该日志。项目自己的日志、截图和其他录制并不自动脱敏；不要把生产凭据或敏感值用于该工作流。
