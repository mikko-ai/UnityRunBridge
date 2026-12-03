# Unity 2022.3 · 无模型实时视觉控制

这是编辑器内的低延迟工具，不是通用通关 AI。稳定菜单用 UI 索引、Scenario 或 Agent 逐步操作；需要根据新画面连续调整的片段，再用 `vision run`。OpenCV 只定位指定模板并驱动真实的 Input System 指针，不理解玩法目标，不调用 Midscene 或云模型。

## 开始前检查

验收范围是 Unity 2022.3.62f2、前台主 Game View、GPU 异步读回和**动态 Input System**。Both 只对实际消费新 Input System 的逻辑有效。不支持 Legacy、Fixed/Manual 更新、锁定指针或后台操控。

项目管理员明确授权后，将以下内容合并到已有的 `.unity-agent/config.json`，不要覆盖其他配置：

```json
{
  "capture": {
    "screenshot": { "enabled": true, "allowAgentRequest": true, "agentImageAccess": "allow" },
    "realtime": { "enabled": true }
  }
}
```

该开关默认关闭。启用后重新加载 Editor Bridge 的路由（例如退出 Play Mode 后重启 Editor），再运行 `unityctl --project "$PROJECT" doctor --realtime-vision`。旧版 CLI/Bridge 不会因配置存在就获得能力。缺少权限、前台或输入后端时停止，不自动改配置、不降级为普通点击。

在独立虚拟环境安装支持实时视觉的 `unity-run-bridge` wheel 和 [OpenCV 锁定依赖](../examples/realtime-vision/requirements.txt)，不修改全局 CLI。可用 `"$VISION_PY" -I -c 'import unityctl.realtime_vision_worker, cv2, numpy'` 检查。仅安装 OpenCV 不够；`vision run` 会在创建 Bridge 会话前验证 worker，且不会从 `PYTHONPATH` 借用仓库源码。

## 运行和监看

```bash
unityctl --project "$PROJECT" vision run \
  --vision-python "$VISION_PY" --profile "$PROFILE" --template "$TEMPLATE" \
  --timeout 20 --watch --record-evidence
```

配置示例，坐标为左上原点的归一化坐标；按使用方模板、画面和测试窗口调整：

```json
{ "roi": [0.15, 0.40, 0.85, 0.75], "threshold": 0.85, "ambiguityMargin": 0.08, "maxHoldMs": 2500 }
```

- 模板要与流中目标尺度匹配；默认取帧长边 384 像素。模板须为 4–128 像素且包含明暗或颜色差异。分数是相似度，不是发生概率；多个近似命中不派发。
- 命令不会接管已有 Bridge 会话。收到 `vision_ready` 再触发短时测试入口。`vision_watch` 输出本次专属链接；打开后把 Unity 切回前台。若需同时看，尽量让监看页可见但不夺取前台焦点。
- 每次只根据最新有效帧派发，丢目标即松手；失焦、断流、停顿或视口改变会撤销控制。旧决定不重放。Ctrl+C 结束该独立运行，不关闭 Unity。
- `--watch` 的临时页随命令退出。也可打开独立监听页面：`unityctl --project "$PROJECT" watch --session-id "$SID" --realtime`。普通 `watch` 不开启采样。
- `--record-evidence` 最多保存 24 条动作元数据，不录像。运行结束后执行 `historyCommand` 回看。实际步骤 PNG 回放与实时区分开；缺少匹配帧时，不在别的画面叠加落点。
- `releaseQueued` 和 `deviceRemoved` 是输入层证据，不是游戏断言。`playerResult: "unverified"` 不等于玩法通过，需另读获准探针、Scenario 断言或游戏端真实反馈。
