import argparse
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from unityctl import __version__, agent_run, game_view_gesture, scenario_routes, ui_index
from unityctl.agent_console import console_status
from unityctl.utf import UtfError, read_test_job, run_tests
from unityctl.build import BuildError, run_build
from unityctl.build_size import analyze_build_size
from unityctl.build_size_scan import SUPPORTED_PLATFORMS, scan_build_assets
from unityctl.client import BridgeClient, BridgeClientError, require_bridge_route
from unityctl.config import (
    ConfigError,
    UNITY_AGENT_BRIDGE_PACKAGE_ID,
    default_bridge_package_ref,
    find_latest_session_path,
    find_unity_project_root,
    init_project_config,
    install_bridge_package,
    is_bridge_package_installed,
    read_json,
    resolve_effective_config,
    validate_project_config,
    write_json,
)
from unityctl.convergence import (
    ConvergenceEditorExited,
    ConvergenceFailed,
    ConvergenceTimeout,
    parse_utc_timestamp,
    poll_until,
)
from unityctl.discovery import (
    BridgeInfo,
    DiscoveryError,
    bridge_info_path,
    discover,
    is_pid_alive,
    is_unity_project_locked,
    read_bridge_info,
)
from unityctl.doctor import (
    REALTIME_VISION_REQUIREMENTS,
    check_requirements,
    project_version_report,
    read_bridge_reference,
    realtime_vision_guidance,
    repair_guidance,
    version_report,
)
from unityctl.editor import start_editor
from unityctl.health import HealthError, run_health
from unityctl.jobs import JobEditorExited, JobFailed, JobTimeout, wait_for_job
from unityctl.scenario import (
    DEFAULT_GESTURE_JOB_TIMEOUT_SECONDS,
    ScenarioContext,
    ScenarioValidationError,
    convert_recording_to_scenario,
    load_scenario,
    run_scenario,
    validate_scenario,
)
from unityctl.session import (
    create_session,
    format_time,
    mark_session_failed,
    update_session_status,
    utc_now,
)
from unityctl.skills import (
    DEFAULT_SKILLS_DIRNAME,
    SkillError,
    install_all_skills,
    resolve_skills_dir,
)
from unityctl.run_events import RunEvents
from unityctl.run_records import RunRecordError, list_runs, show_run
from unityctl.plugins import init_midscene_config
from unityctl.watch import create_watch_server, read_events, watch_command
from unityctl.summary import build_summary, classify_log, load_log_rules, read_jsonl, write_summary


class CliError(RuntimeError):
    def __init__(self, code: str, message: str, extra: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.extra = extra or {}


class _HelpFormatter(argparse.RawDescriptionHelpFormatter, argparse.ArgumentDefaultsHelpFormatter):
    pass


def _add_project_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--project",
        dest="project_path",
        metavar="PATH",
        help="Unity 项目根目录（默认从当前目录向上查找）",
    )


def _add_session_options(parser: argparse.ArgumentParser, required: bool = True) -> None:
    session = parser.add_mutually_exclusive_group(required=required)
    session.add_argument(
        "--session-path",
        metavar="PATH",
        help="session 目录的绝对路径（.unity-agent/sessions/<sessionId>/）",
    )
    session.add_argument(
        "--latest",
        action="store_true",
        help="使用最近创建的 session",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="unityctl",
        description=(
            "通过 Unity Agent Bridge 控制 Unity Editor 的 CLI 工具。"
            "所有命令以 JSON 输出到 stdout；失败时 stderr 输出 {\"ok\": false, ...}。"
        ),
        epilog=(
            "示例:\n"
            "  unityctl init --yes\n"
            "  unityctl config validate\n"
            "  unityctl start\n"
            "  unityctl play --session login-flow --scene Assets/Scenes/Login.unity\n"
            "  unityctl stop --latest\n"
            "  unityctl click MainCanvas/StartButton\n"
            "  unityctl input MainCanvas/NameField --text \"Alice\" --submit\n"
            "  unityctl set-value MainCanvas/VolumeSlider --value 0.5\n"
            "  unityctl gameplay list\n"
            "  unityctl record start --latest\n"
            "  unityctl record stop\n"
            "  unityctl profile start --latest\n"
            "  unityctl profile stop\n"
            "  unityctl scenario validate login-flow.json\n"
            "  unityctl scenario run login-flow.json\n"
            "  unityctl build --target StandaloneOSX\n"
            "  unityctl health\n"
            "  unityctl doctor\n"
            "\n"
            "使用 unityctl <命令> --help 查看单个命令的详细参数。"
        ),
        formatter_class=_HelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"unityctl {__version__}")
    parser.add_argument(
        "--project",
        dest="global_project_path",
        metavar="PATH",
        help="Unity 项目根目录；可作为各子命令 --project 的全局默认值",
    )
    subparsers = parser.add_subparsers(
        dest="command",
        required=True,
        title="命令",
        metavar="COMMAND",
    )

    init = subparsers.add_parser(
        "init",
        help="初始化 .unity-agent 配置目录",
        description=(
            "在 Unity 项目根目录创建 .unity-agent/config.json、config.local.json 和 schema 文件。"
            "同时检测 Packages/manifest.json 是否包含 bridge 包依赖；"
            "缺失时在交互终端中询问是否写入，或使用 --install-package 直接写入。"
        ),
        formatter_class=_HelpFormatter,
    )
    _add_project_option(init)
    init.add_argument(
        "--unity",
        dest="unity_path",
        metavar="PATH",
        help="Unity 可执行文件路径（写入 config.local.json）",
    )
    init.add_argument("--unity-version", help="Unity 版本号（写入 config.json）")
    init.add_argument(
        "--port",
        dest="preferred_port",
        type=int,
        default=17890,
        help="Bridge 期望监听端口",
    )
    init.add_argument(
        "--scene",
        dest="default_scene",
        metavar="PATH",
        help="默认场景路径，例如 Assets/Scenes/Main.unity",
    )
    init.add_argument(
        "--yes",
        action="store_true",
        help="跳过交互确认（脚本/CI 使用）",
    )
    init.add_argument(
        "--force",
        action="store_true",
        help="用初始值覆盖已有 config.json / config.local.json；常规补文件请不要使用",
    )
    package_group = init.add_mutually_exclusive_group()
    package_group.add_argument(
        "--install-package",
        action="store_true",
        help="若 Packages/manifest.json 缺少 bridge 包依赖，直接写入（不询问）",
    )
    package_group.add_argument(
        "--no-install-package",
        action="store_true",
        help="跳过 Packages/manifest.json 依赖检测与写入",
    )
    init.add_argument(
        "--package-ref",
        metavar="REF",
        help=(
            "写入 manifest 的依赖引用，例如 git URL 或 file: 路径"
            "（默认指向与 unityctl 版本一致的 upm tag）"
        ),
    )

    plugins = subparsers.add_parser("plugins", help="管理用户级插件配置，不需要 Unity 工程")
    plugin_commands = plugins.add_subparsers(dest="plugin_command", required=True)
    plugin_init = plugin_commands.add_parser(
        "init",
        help="仅创建缺失的插件配置模板，不覆盖已有文件",
        epilog="Midscene 的 protocol 可选：openai-chat（默认）或 openai-responses（gpt-5 / gpt-6）。",
    )
    plugin_init.add_argument("plugin", choices=("midscene",))

    config = subparsers.add_parser(
        "config",
        help="查看或校验项目配置",
        formatter_class=_HelpFormatter,
    )
    _add_project_option(config)
    config_subparsers = config.add_subparsers(
        dest="config_command",
        required=True,
        title="子命令",
        metavar="SUBCOMMAND",
    )
    config_subparsers.add_parser(
        "show",
        help="输出合并后的有效配置（项目配置 + 本机配置）",
        formatter_class=_HelpFormatter,
    )
    config_subparsers.add_parser(
        "validate",
        help="校验 config.json 与 config.local.json",
        formatter_class=_HelpFormatter,
    )
    set_local = config_subparsers.add_parser(
        "set-local",
        help="更新 config.local.json 中的单个字段",
        formatter_class=_HelpFormatter,
    )
    set_local.add_argument(
        "key",
        help="字段名，例如 unityExecutablePath",
    )
    set_local.add_argument(
        "value",
        help="字段值",
    )

    status = subparsers.add_parser(
        "status",
        help="查询 Unity Editor 当前状态",
        description="通过 Bridge 获取 editorState、编译结果、当前场景等信息。",
        formatter_class=_HelpFormatter,
    )
    _add_project_option(status)

    play = subparsers.add_parser(
        "play",
        help="进入 Play Mode",
        description=(
            "可选打开场景并创建 session 记录运行日志。"
            "未指定 --scene 时使用 config.json 中的 defaultScene；若也未配置则播放当前场景。"
            "默认等待进入 Play Mode；若存在编译错误则失败。"
        ),
        formatter_class=_HelpFormatter,
    )
    _add_project_option(play)
    play.add_argument(
        "--session",
        dest="session_name",
        metavar="NAME",
        help="创建 session 并记录 unity-console.jsonl（位于 .unity-agent/sessions/）",
    )
    play.add_argument(
        "--scene",
        dest="scene_path",
        metavar="PATH",
        help="进入 Play Mode 前打开的场景路径（覆盖 config.json 中的 defaultScene）",
    )
    play.add_argument("--task", default="", help="session 任务描述（写入 session.json）")
    play.add_argument(
        "--trigger",
        default="agent",
        help="session 触发来源（写入 session.json）",
    )
    play.add_argument(
        "--timeout",
        type=float,
        default=None,
        metavar="SECONDS",
        help="等待收敛的超时秒数（默认读取 config.json 中的 playSeconds）",
    )
    play.add_argument(
        "--no-wait",
        action="store_true",
        help="发送 play 请求后立即返回，不等待进入 Play Mode",
    )

    stop = subparsers.add_parser(
        "stop",
        help="退出 Play Mode",
        description="可选关联 session：退出后生成 summary.json。",
        formatter_class=_HelpFormatter,
    )
    _add_project_option(stop)
    stop.add_argument(
        "--session-path",
        metavar="PATH",
        help="关联的 session 目录；与 --latest 二选一",
    )
    stop.add_argument(
        "--latest",
        action="store_true",
        help="关联最近创建的 session",
    )
    stop.add_argument(
        "--timeout",
        type=float,
        default=None,
        metavar="SECONDS",
        help="等待退出 Play Mode 的超时秒数（默认读取 config.json 中的 stopSeconds）",
    )
    stop.add_argument(
        "--no-wait",
        action="store_true",
        help="发送 stop 请求后立即返回，不等待 Editor 回到 idle",
    )

    pause = subparsers.add_parser(
        "pause",
        help="暂停 Play Mode",
        description="暂停当前 Play Mode（等同 Editor 中的暂停按钮），用 resume 恢复。",
        formatter_class=_HelpFormatter,
    )
    _add_project_option(pause)

    resume = subparsers.add_parser(
        "resume",
        help="恢复 Play Mode",
        description="恢复被 pause 暂停的 Play Mode。",
        formatter_class=_HelpFormatter,
    )
    _add_project_option(resume)

    open_scene = subparsers.add_parser(
        "open-scene",
        help="在 Editor 中打开场景",
        formatter_class=_HelpFormatter,
    )
    _add_project_option(open_scene)
    open_scene.add_argument(
        "scene_path",
        metavar="PATH",
        help="场景路径，例如 Assets/Scenes/Login.unity",
    )

    start = subparsers.add_parser(
        "start",
        help="启动 Unity Editor 进程",
        description="默认等待 Bridge 握手完成（写出 bridge.json 并可连接）。",
        formatter_class=_HelpFormatter,
    )
    _add_project_option(start)
    start.add_argument(
        "--unity",
        dest="unity_path",
        metavar="PATH",
        help="覆盖 config.local.json 中的 Unity 可执行文件路径",
    )
    start.add_argument(
        "--log-file",
        metavar="PATH",
        help="Editor 日志文件路径（默认 .unity-agent/unity-editor.log）",
    )
    start.add_argument(
        "--no-wait",
        action="store_true",
        help="启动进程后立即返回，不等待 Bridge 握手",
    )

    logs = subparsers.add_parser(
        "logs",
        help="读取 session 的 Unity 控制台日志",
        description=(
            "从 session 目录的 unity-console.jsonl 读取 Unity Console 日志，"
            "按时间顺序返回过滤后最近的 N 条（含 type、message、stackTrace、runIndex 等字段）。"
            "每条日志附带 line 字段（在 unity-console.jsonl 中的 1-based 行号），"
            "便于回到完整日志中查看上下文。runIndex 标记该日志属于第几轮 Play Mode 运行。"
        ),
        formatter_class=_HelpFormatter,
    )
    _add_project_option(logs)
    _add_session_options(logs)
    logs.add_argument(
        "--limit",
        type=int,
        default=100,
        metavar="N",
        help="返回过滤后最近的 N 条日志",
    )
    logs.add_argument(
        "--grep",
        metavar="TEXT",
        help="只返回 message 包含该子串的日志（不区分大小写）",
    )
    logs.add_argument(
        "--type",
        dest="types",
        metavar="TYPES",
        help="按日志类型过滤，逗号分隔（如 Error,Exception,Warning,Log,Assert）",
    )
    logs.add_argument(
        "--after-sequence",
        type=int,
        metavar="N",
        help="只返回 sequence 大于 N 的日志（用于跳过已读日志、只看增量）",
    )
    logs.add_argument(
        "--run",
        type=int,
        metavar="N",
        help="只返回第 N 轮 Play Mode 运行的日志（runIndex == N；0 表示首轮运行前的编辑期日志）",
    )
    logs.add_argument(
        "--include-events",
        action="store_true",
        help="包含 Bridge 写入的运行边界事件行（type=BridgeEvent，默认过滤）",
    )

    errors = subparsers.add_parser(
        "errors",
        help="读取 session 中的错误与阻塞日志",
        description="按 .unity-agent/log-rules.json 中的 ignore 规则过滤后返回 problem/blocking 级别条目。",
        formatter_class=_HelpFormatter,
    )
    _add_project_option(errors)
    _add_session_options(errors)

    summary = subparsers.add_parser(
        "summary",
        help="读取 session 的 summary.json",
        description=(
            "读取 session 的运行结果汇总。status 取值："
            "passed（无问题）、problem_detected（出现普通 Error 日志，需结合日志判断）、"
            "failed（出现 Exception/Assert 等 blocking problem，或进程级失败，"
            "原因见 failedReason）。runs 按 Play Mode 轮次分组统计；"
            "manualInterventionDetected 为 true 表示有人在 Editor 中手动重新进入过 "
            "Play Mode，结果可能混入非受控运行。"
        ),
        formatter_class=_HelpFormatter,
    )
    _add_project_option(summary)
    _add_session_options(summary)

    refresh = subparsers.add_parser(
        "refresh",
        help="触发脚本重编译并等待完成",
        description=(
            "触发 AssetDatabase.Refresh() 并轮询直到编译结束，"
            "返回 compilationSucceeded 与 compilationErrors。"
            "改完代码后用它验证编译是否通过。"
        ),
        formatter_class=_HelpFormatter,
    )
    _add_project_option(refresh)
    refresh.add_argument(
        "--timeout",
        type=float,
        default=None,
        metavar="SECONDS",
        help="等待编译完成的超时秒数（默认读取 config.json 中的 playSeconds）",
    )

    doctor = subparsers.add_parser(
        "doctor",
        help="诊断项目配置、Bridge 版本和连通性",
        description="只读检查 CLI、Skill、配置格式、UPM/Bridge 版本和任务所需能力；不会修改项目。",
        formatter_class=_HelpFormatter,
    )
    _add_project_option(doctor)
    doctor.add_argument("--skills-target", metavar="PATH",
                        help="要检查的 Skill 根目录（同 skills --target；默认工程的 .agents/skills）")
    doctor.add_argument("--require-capability", action="append", default=[], metavar="NAME",
                        help="核验任务必需的 Bridge 能力，可重复指定")
    doctor.add_argument("--require-route", action="append", nargs=2, default=[], metavar=("METHOD", "PATH"),
                        help="核验任务必需的 Bridge 路由，可重复指定；不会调用该路由")

    doctor.add_argument("--scenario-routes", action="store_true",
                        help="核验条件路由所需端点（不调用探针、不点击）")
    doctor.add_argument("--realtime-vision", action="store_true",
                        help="只读检查实时视觉路由、许可、主 Game View 和动态 Input System")

    build = subparsers.add_parser(
        "build",
        help="独立 batchmode 进程构建 Player（不经过 Bridge）",
        description=(
            "spawn 一个新的 Unity batchmode 进程执行构建，与正在运行、供交互调试的 Editor 实例"
            "完全独立；两者不能同时持有同一个项目，构建前会检测 Temp/UnityLockfile 是否被占用。"
            "构建目标用 Unity 原生 -buildTarget 传递，报告写在 "
            ".unity-agent/builds/<buildId>/build-report.json。"
        ),
        formatter_class=_HelpFormatter,
    )
    _add_project_option(build)
    build.add_argument(
        "--target",
        metavar="TARGET",
        help="Unity 原生 BuildTarget 名，例如 StandaloneOSX/StandaloneWindows64/Android/iOS/WebGL；"
        "缺省使用项目当前 active build target（省略 -buildTarget 参数）",
    )
    build.add_argument(
        "--output",
        dest="output_path",
        metavar="PATH",
        help="构建产物路径（含文件名，平台相关扩展名需自己给对，如 .app/.exe/.apk）；"
        "缺省写到 .unity-agent/builds/<buildId>/Build/ 下按 target 推断的默认文件名",
    )
    build.add_argument(
        "--timeout",
        type=float,
        default=None,
        metavar="SECONDS",
        help="等待构建进程结束的超时时间（秒），默认读取 config.json 的 timeouts.buildSeconds（3600）",
    )

    build.add_argument("--clean", action="store_true", help="使用 Unity CleanBuildCache 完整重构建 Player 数据")

    build_size = subparsers.add_parser(
        "build-size",
        help="只读分析构建归档、交付体积及资源导入风险",
        description="不启动 Unity。构建日志、实际交付文件以及静态扫描使用不同口径。",
        formatter_class=_HelpFormatter,
    )
    _add_project_option(build_size)
    report_input = build_size.add_mutually_exclusive_group()
    report_input.add_argument("--build-dir", type=Path, help="含 build.log 和 build-report.json 的构建归档")
    report_input.add_argument("--log", type=Path, help="独立 Editor 或 batchmode 构建日志")
    build_size.add_argument("--artifact", type=Path, help="要计量的交付文件或目录")
    build_size.add_argument("--report-budget-mib", help="日志未压缩总量预算（MiB）")
    build_size.add_argument("--artifact-budget-mib", help="实际交付文件或目录字节总量预算（MiB）")
    build_size.add_argument("--scan-platform", choices=SUPPORTED_PLATFORMS, help="指定平台并扫描目标项目 Assets")
    build_size.add_argument("--max-texture-size", type=int, default=2048, help="静态扫描纹理边长提示阈值（像素）")
    build_size.add_argument("--top", type=int, default=15, help="输出日志中最大的 N 个资源（1–1000）")

    health = subparsers.add_parser(
        "health",
        help="项目健康检查（编译/缺失脚本/构建场景列表/包一致性/离线资源检查）",
        description=(
            "doctor 回答『环境能不能跑』，health 回答『项目干不干净』：默认跑全部检查项，"
            "可用 --check 只跑指定项。需要 Bridge 的检查项在 Bridge 不可达时标记为 skipped 并说明原因，"
            "不计入整体失败。退出码：pass/warn 为 0，fail 为 1（CI 门禁友好）。"
        ),
        formatter_class=_HelpFormatter,
    )
    _add_project_option(health)
    health.add_argument(
        "--check",
        metavar="NAME[,NAME...]",
        help="只运行指定检查项（逗号分隔），可选：compilation,missing_scripts,build_scenes,packages,assets；"
        "缺省运行全部",
    )
    health.add_argument(
        "--timeout",
        type=float,
        default=None,
        metavar="SECONDS",
        help="compilation 检查等待编译完成、missing_scripts 检查等待 prefab 扫描 job 完成的超时时间（秒）",
    )

    ui_index.add_parser(subparsers, _add_project_option)

    hierarchy = subparsers.add_parser(
        "hierarchy",
        help="查询场景 Hierarchy 结构（只读）",
        description="通过 Bridge 的 /hierarchy/* 端点查询场景树，输出原样为 Bridge 的 JSON 信封。",
        formatter_class=_HelpFormatter,
    )
    _add_project_option(hierarchy)
    hierarchy_subparsers = hierarchy.add_subparsers(
        dest="hierarchy_command",
        required=True,
        title="子命令",
        metavar="SUBCOMMAND",
    )
    hierarchy_subparsers.add_parser(
        "roots",
        help="列出所有已加载场景（含 DontDestroyOnLoad）的根节点",
        formatter_class=_HelpFormatter,
    )

    hierarchy_tree = hierarchy_subparsers.add_parser(
        "tree",
        help="从指定节点向下遍历子树",
        formatter_class=_HelpFormatter,
    )
    hierarchy_tree.add_argument("path", help="节点 path 或 instanceId（纯数字视为 instanceId）")
    hierarchy_tree.add_argument("--scene", help="多场景同名 path 命中歧义时用于消歧")
    hierarchy_tree.add_argument("--depth", type=int, default=3, help="向下遍历层数，-1 为不限层")
    hierarchy_tree.add_argument("--page-size", type=int, dest="page_size", help="单页节点数（默认 50，上限 500）")
    hierarchy_tree.add_argument("--cursor", help="续扫游标（上次响应的 nextCursor）")

    hierarchy_find = hierarchy_subparsers.add_parser(
        "find",
        help="按过滤条件搜索节点（全 AND 组合）",
        formatter_class=_HelpFormatter,
    )
    hierarchy_find.add_argument("--name", help="精确匹配节点名")
    hierarchy_find.add_argument("--name-contains", dest="nameContains", help="节点名包含子串（不区分大小写）")
    hierarchy_find.add_argument("--name-regex", dest="nameRegex", help="节点名匹配 .NET 正则")
    hierarchy_find.add_argument("--path-glob", dest="pathGlob", help="path 通配（* 匹配一段，** 匹配多段）")
    hierarchy_find.add_argument("--component", help="组件短名或 FQN（含派生类）")
    hierarchy_find.add_argument("--interface", help="接口短名或 FQN（任一组件实现即匹配）")
    hierarchy_find.add_argument("--missing-script", dest="missingScript", action="store_true", help="只要含缺失脚本引用的节点")
    hierarchy_find.add_argument("--tag", help="按 tag 过滤")
    hierarchy_find.add_argument("--layer", help="按 layer 过滤（名字或数字）")
    hierarchy_find.add_argument("--under", help="限定子树的 path 或 instanceId")
    hierarchy_find.add_argument("--scene", help="限定场景名（含 DontDestroyOnLoad）")
    active_group = hierarchy_find.add_mutually_exclusive_group()
    active_group.add_argument("--active-only", dest="active", action="store_const", const="only", help="只要 activeInHierarchy 的节点")
    active_group.add_argument("--inactive-only", dest="active", action="store_const", const="none", help="只要非 activeInHierarchy 的节点")
    hierarchy_find.add_argument("--text-contains", dest="textContains", help="Text/TMP 文本包含子串（不区分大小写）")
    hierarchy_find.add_argument("--where", help="受限属性过滤：Component.property<op>value，op 为 = != > < >= <=")
    hierarchy_find.add_argument("--sort-by", dest="sortBy", metavar="Component.prop", help="按属性排序（在分页前）")
    hierarchy_find.add_argument("--desc", action="store_true", help="配合 --sort-by 降序排序")
    hierarchy_find.add_argument("--count", dest="countOnly", action="store_true", help="只返回命中数量，不返回节点列表")
    hierarchy_find.add_argument("--page-size", type=int, dest="page_size", help="单页节点数（默认 50，上限 500）")
    hierarchy_find.add_argument("--cursor", help="续扫游标（上次响应的 nextCursor）")

    hierarchy_ancestors = hierarchy_subparsers.add_parser(
        "ancestors",
        help="列出目标节点的祖先（近到远）",
        formatter_class=_HelpFormatter,
    )
    hierarchy_ancestors.add_argument("path", help="节点 path 或 instanceId")
    hierarchy_ancestors.add_argument("--scene", help="多场景同名 path 命中歧义时用于消歧")
    hierarchy_ancestors.add_argument("--component", help="只返回含该组件（含派生类）的祖先")

    hierarchy_inspect = hierarchy_subparsers.add_parser(
        "inspect",
        help="查看目标节点的完整组件/属性详情",
        formatter_class=_HelpFormatter,
    )
    hierarchy_inspect.add_argument("path", help="节点 path 或 instanceId")
    hierarchy_inspect.add_argument("--scene", help="多场景同名 path 命中歧义时用于消歧")

    snapshot = subparsers.add_parser(
        "snapshot",
        help="截取 Game View 截图（需 Play Mode）",
        description=(
            "通过 Bridge 的异步 job 截取当前 Game View 画面，落盘为 PNG 并等待 job 完成。"
            "受 config.json 中 capture.screenshot 配置项管控（总开关/配额/最大边长/agent 权限）。"
        ),
        formatter_class=_HelpFormatter,
    )
    _add_project_option(snapshot)
    snapshot.add_argument(
        "--reason",
        default="agent",
        help="截图触发原因，写入 capture 配额统计维度（默认 agent，即 agent 主动发起）",
    )
    snapshot.add_argument(
        "--max-long-edge",
        type=int,
        dest="max_long_edge",
        metavar="PIXELS",
        help="覆盖 config.json 中 capture.screenshot.maxLongEdge（单次调用生效）",
    )
    snapshot.add_argument(
        "--target-directory",
        dest="target_directory",
        metavar="PATH",
        help="覆盖输出目录（必须在 .unity-agent/sessions/ 或 .unity-agent/scratch/ 之下）；默认按当前 session 自动解析",
    )
    snapshot.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        metavar="SECONDS",
        help="等待截图 job 完成的超时秒数",
    )
    snapshot.add_argument(
        "--annotate",
        action="store_true",
        help="额外生成标注 PNG 与 annotations.json sidecar（不修改场景 Hierarchy）",
    )

    hit_test = subparsers.add_parser(
        "hit-test",
        help="对截图像素坐标做 UGUI + Physics3D 命中探测（需 Play Mode）",
        description=(
            "把 PNG/图像左上原点坐标转换为 Game View 屏幕坐标，分别返回 ugui.hits 与 physics3d.hits。"
            "不依赖 interaction capability，NoUGUI 下仍可探测 3D Physics。"
        ),
        formatter_class=_HelpFormatter,
    )
    _add_project_option(hit_test)
    hit_test.add_argument("--x", type=float, required=True, help="图像 X（左上原点）")
    hit_test.add_argument("--y", type=float, required=True, help="图像 Y（左上原点）")
    hit_test.add_argument(
        "--image-width",
        type=float,
        required=True,
        dest="image_width",
        help="截图/图像宽度",
    )
    hit_test.add_argument(
        "--image-height",
        type=float,
        required=True,
        dest="image_height",
        help="截图/图像高度",
    )

    click_at = subparsers.add_parser(
        "click-at",
        help="按 Game View 截图像素点击 UGUI（需 Play Mode）",
    )
    _add_project_option(click_at)
    for coordinate in ("x", "y"):
        click_at.add_argument(f"--{coordinate}", type=float, required=True, help="图像坐标（左上原点）")
    for dimension in ("image-width", "image-height", "reference-width", "reference-height"):
        click_at.add_argument(f"--{dimension}", type=int, required=True)

    click_cmd = subparsers.add_parser(
        "click",
        help="点击 UGUI 节点（需 Play Mode）",
        description=(
            "通过 Bridge 的 /interaction/click 端点模拟指针点击。默认对目标节点 screenRect "
            "中心做射线检测：被遮挡返回 occluded（并附 blockedBy 指出遮挡者），命中链上没有 "
            "点击处理器返回 no_click_handler；--force 跳过射线检测，直接对目标节点派发事件链。"
        ),
        formatter_class=_HelpFormatter,
    )
    _add_project_option(click_cmd)
    click_cmd.add_argument("path", help="节点 path 或 instanceId")
    click_cmd.add_argument(
        "--force",
        action="store_true",
        help="跳过射线遮挡检测，直接对目标节点派发点击事件链",
    )
    click_cmd.add_argument("--scene", help="多场景同名 path 命中歧义时用于消歧")

    input_cmd = subparsers.add_parser(
        "input",
        help="向 InputField/TMP_InputField 写入文本（需 Play Mode）",
        description=(
            "通过 Bridge 的 /interaction/input 端点设置输入框文本"
            "（自然触发 onValueChanged）；--submit 额外触发 onEndEdit/onSubmit 并取消选中。"
        ),
        formatter_class=_HelpFormatter,
    )
    _add_project_option(input_cmd)
    input_cmd.add_argument("path", help="节点 path 或 instanceId")
    input_source = input_cmd.add_mutually_exclusive_group(required=True)
    input_source.add_argument("--text", help="要写入的非敏感测试文本")
    input_source.add_argument("--text-env", metavar="NAME", help="从本机环境变量读取测试值，不写进命令行参数")
    input_cmd.add_argument(
        "--submit",
        action="store_true",
        help="写入后触发 onEndEdit/onSubmit 并取消选中",
    )
    input_cmd.add_argument("--scene", help="多场景同名 path 命中歧义时用于消歧")

    set_value_cmd = subparsers.add_parser(
        "set-value",
        help="设置 Slider/Toggle/Scrollbar/Dropdown/ScrollRect 的值（需 Play Mode）",
        description=(
            "通过 Bridge 的 /interaction/set-value 端点设值，经组件属性 setter 自然触发 "
            "onValueChanged。--value 按 JSON 解析（数字/布尔/对象），"
            "例如 --value 0.5、--value true、--value '{\"x\": 0.5, \"y\": 0.2}'。"
        ),
        formatter_class=_HelpFormatter,
    )
    _add_project_option(set_value_cmd)
    set_value_cmd.add_argument("path", help="节点 path 或 instanceId")
    set_value_cmd.add_argument(
        "--value",
        required=True,
        help="要设置的值，JSON 字面量（数字/布尔/对象）；非法 JSON 时按裸字符串传递",
    )
    set_value_cmd.add_argument(
        "--component",
        help="显式指定组件（节点上有多个可设值组件时必填），如 Slider/Toggle/Scrollbar/Dropdown/ScrollRect",
    )
    set_value_cmd.add_argument("--scene", help="多场景同名 path 命中歧义时用于消歧")

    long_press_cmd = subparsers.add_parser(
        "long-press",
        help="长按 UGUI 节点（异步 job，需 Play Mode）",
        description=(
            "通过 Bridge 的 /interaction/long-press 启动跨帧长按：pointerEnter→Down→保持→Up→Exit，"
            "默认不发送 pointerClick。HTTP 立即返回 jobId，本命令自动轮询至终态。"
        ),
        formatter_class=_HelpFormatter,
    )
    _add_project_option(long_press_cmd)
    long_press_cmd.add_argument("path", help="节点 path 或 instanceId")
    long_press_cmd.add_argument(
        "--duration",
        type=float,
        default=0.5,
        dest="duration_seconds",
        metavar="SECONDS",
        help="长按持续时间（秒，默认 0.5）",
    )
    long_press_cmd.add_argument(
        "--force",
        action="store_true",
        help="跳过射线遮挡检测，直接对目标节点派发",
    )
    long_press_cmd.add_argument("--scene", help="多场景同名 path 命中歧义时用于消歧")
    long_press_cmd.add_argument(
        "--timeout",
        type=float,
        default=None,
        metavar="SECONDS",
        help="等待手势 job 完成的超时秒数（默认至少覆盖手势时长与服务端清理窗口）",
    )

    drag_cmd = subparsers.add_parser(
        "drag",
        help="拖拽 UGUI 节点（异步 job，需 Play Mode）",
        description=(
            "通过 Bridge 的 /interaction/drag 启动跨帧拖拽："
            "Enter→Down→initializePotentialDrag→beginDrag→drag*→endDrag→Up→Exit。"
            "delta 使用 Unity 屏幕像素（右/上为正）。HTTP 立即返回 jobId，本命令自动轮询。"
        ),
        formatter_class=_HelpFormatter,
    )
    _add_project_option(drag_cmd)
    drag_cmd.add_argument("path", help="节点 path 或 instanceId")
    drag_cmd.add_argument("--delta-x", type=float, required=True, dest="delta_x", help="水平位移（右为正）")
    drag_cmd.add_argument("--delta-y", type=float, required=True, dest="delta_y", help="垂直位移（上为正）")
    drag_cmd.add_argument(
        "--duration",
        type=float,
        default=0.3,
        dest="duration_seconds",
        metavar="SECONDS",
        help="拖拽持续时间（秒，默认 0.3）",
    )
    drag_cmd.add_argument(
        "--steps",
        type=int,
        default=8,
        help="拖拽插值步数（默认 8）",
    )
    drag_cmd.add_argument(
        "--force",
        action="store_true",
        help="跳过射线遮挡检测，直接对目标节点派发",
    )
    drag_cmd.add_argument("--scene", help="多场景同名 path 命中歧义时用于消歧")
    drag_cmd.add_argument(
        "--timeout",
        type=float,
        default=None,
        metavar="SECONDS",
        help="等待手势 job 完成的超时秒数（默认至少覆盖手势时长与服务端清理窗口）",
    )

    gameplay = subparsers.add_parser(
        "gameplay",
        help="列出/调用零侵入 gameplay 命令（需 Play Mode，默认关闭）",
        description=(
            "通过 Bridge 的 /gameplay/* 端点发现并调用游戏侧暴露的命令。两条发现通道："
            "duck-typed attribute（游戏代码用 AgentCommandAttribute 标注公开静态方法，"
            "不依赖本包）与 config.json 里 gameplay.whitelist 配置的完全限定方法名白名单。"
            "受 config.json 的 gameplay.enabled 总开关控制，默认 false（安全默认）。"
        ),
        formatter_class=_HelpFormatter,
    )
    _add_project_option(gameplay)
    gameplay_subparsers = gameplay.add_subparsers(
        dest="gameplay_command",
        required=True,
        title="子命令",
        metavar="SUBCOMMAND",
    )
    gameplay_subparsers.add_parser(
        "list",
        help="列出当前可调用的命令菜单",
        formatter_class=_HelpFormatter,
    )
    gameplay_invoke = gameplay_subparsers.add_parser(
        "invoke",
        help="调用一个命令",
        formatter_class=_HelpFormatter,
    )
    gameplay_invoke.add_argument("name", help="命令名（attribute 命令的短名，或白名单里的完全限定名）")
    gameplay_invoke.add_argument(
        "--args",
        default=None,
        metavar="JSON",
        help='参数，JSON 对象字符串，例如 \'{"amount": 100}\'（默认空对象）',
    )

    record = subparsers.add_parser(
        "record",
        help="录制 UGUI 语义动作（actions.jsonl，需 Play Mode）",
        description=(
            "通过 Bridge 的 /recording/* 端点录制点击（按 hierarchy path 记录，非坐标）与"
            "输入框失焦，写出 actions.jsonl 与 recording-meta.json。"
            "domain reload / 退出 Play Mode 会打断录制，stop/status 会如实报告 interrupted。"
        ),
        formatter_class=_HelpFormatter,
    )
    _add_project_option(record)
    record_subparsers = record.add_subparsers(
        dest="record_command",
        required=True,
        title="子命令",
        metavar="SUBCOMMAND",
    )
    record_start = record_subparsers.add_parser(
        "start",
        help="开始录制",
        formatter_class=_HelpFormatter,
    )
    _add_session_options(record_start, required=False)
    record_start.add_argument(
        "--target-directory",
        metavar="PATH",
        help="直接指定输出目录（须在 .unity-agent/sessions 或 .unity-agent/scratch 下）；"
        "与 --session-path/--latest 三选一，都不给时由 Bridge 按当前 session 自动解析",
    )
    record_subparsers.add_parser(
        "stop",
        help="停止录制，返回 actionsPath/actionCount/interrupted",
        formatter_class=_HelpFormatter,
    )
    record_subparsers.add_parser(
        "status",
        help="查询当前录制状态",
        formatter_class=_HelpFormatter,
    )

    profile = subparsers.add_parser(
        "profile",
        help="采样 ProfilerRecorder 逐帧计数器（metrics.jsonl，需 Play Mode）",
        description=(
            "通过 Bridge 的 /profiling/* 端点采样固定计数器集（frameTimeMs/gcAllocBytes/"
            "drawCalls/setPassCalls/triangles/totalMemoryBytes/gcMemoryBytes），写出 metrics.jsonl。"
            "计数器在当前 Unity 版本/渲染管线下缺失时记入 unavailableMetrics，不静默返回 0。"
            "Editor 内采样含 Editor 开销，绝对值不代表真机性能，只用于同机同项目改动前后的相对回归比较。"
        ),
        formatter_class=_HelpFormatter,
    )
    _add_project_option(profile)
    profile_subparsers = profile.add_subparsers(
        dest="profile_command",
        required=True,
        title="子命令",
        metavar="SUBCOMMAND",
    )
    profile_start = profile_subparsers.add_parser(
        "start",
        help="开始采样",
        formatter_class=_HelpFormatter,
    )
    _add_session_options(profile_start, required=False)
    profile_start.add_argument(
        "--target-directory",
        metavar="PATH",
        help="直接指定输出目录（须在 .unity-agent/sessions 或 .unity-agent/scratch 下）；"
        "与 --session-path/--latest 三选一，都不给时由 Bridge 按当前 session 自动解析",
    )
    profile_subparsers.add_parser(
        "stop",
        help="停止采样，返回 metricsPath/frameCount/interrupted/aggregates（avg/max/p95）",
        formatter_class=_HelpFormatter,
    )
    profile_subparsers.add_parser(
        "status",
        help="查询当前采样状态",
        formatter_class=_HelpFormatter,
    )

    scenario = subparsers.add_parser(
        "scenario",
        help="运行/校验 scenario 文件，或从录制生成草稿",
        description=(
            "scenario 是线性步骤表：控制（open-scene/play/stop/pause/resume）+ "
            "操作（click/input/set-value/invoke）+ 观测（screenshot/snapshot）+ "
            "收敛（wait-for）+ 断言（assert，四选一 source：ui/log/gameplay/metric）。"
            "run 会创建独立 session，产出 artifacts/scenario-result.json 并把断言结果并入 summary.json。"
        ),
        formatter_class=_HelpFormatter,
    )
    _add_project_option(scenario)
    scenario_subparsers = scenario.add_subparsers(
        dest="scenario_command",
        required=True,
        title="子命令",
        metavar="SUBCOMMAND",
    )
    scenario_run = scenario_subparsers.add_parser(
        "run",
        help="执行 scenario 文件（需 Bridge 可达）",
        formatter_class=_HelpFormatter,
    )
    scenario_run.add_argument("file", metavar="FILE", help="scenario JSON 文件路径")
    scenario_run.add_argument(
        "--session",
        dest="session_name",
        metavar="NAME",
        help="session 名字（默认取 scenario 的 name 字段）",
    )
    scenario_run.add_argument(
        "--timeout-scale",
        type=float,
        default=1.0,
        metavar="F",
        help="全局缩放 wait-for/assert/收敛等待的超时秒数（CI 环境偏慢时可调大）",
    )

    scenario_run.add_argument("--observe", action="store_true", help="在 session 中记录实时步骤事件")
    scenario_run.add_argument("--observe-frames", choices=("all", "keyframes"), default="all",
                              help="keyframes 不自动截点击前画面；保留显式截图和按配置采集的失败截图")

    for command, help_text in (
        ("validate-routes", "离线校验工程内的条件规则及所有分支"),
        ("preview-routes", "只读取事实并预览分支，不创建会话或点击"),
        ("run-routes", "唯一命中才执行，自动记录 Watch 事件"),
    ):
        route_cmd = scenario_subparsers.add_parser(command, help=help_text)
        route_cmd.add_argument("file", metavar="RULES", help="Unity 工程内规则文件（相对于工程根目录）")
        if command == "run-routes":
            route_cmd.add_argument("--session", dest="session_name", metavar="NAME")
            route_cmd.add_argument("--observe-frames", choices=("all", "keyframes"), default="all",
                                   help="只保留显式截图和按配置采集的失败截图")
            route_cmd.set_defaults(timeout_scale=1.0, observe=True)

    pointer = subparsers.add_parser("game-view-gesture", help="在前台 Game View 执行显式选择的玩家输入轨迹")
    _add_project_option(pointer)
    gesture = pointer.add_subparsers(dest="gesture_action", required=True)
    pointer_run = gesture.add_parser("run", help="按下、跨帧移动／保持、释放")
    pointer_run.add_argument("--backend", required=True, help="显式选择后端；例如 input-system")
    pointer_run.add_argument("--trajectory", required=True, type=Path, help="包含参考尺寸和带时间坐标的 JSON 文件")
    pointer_run.add_argument("--frame-token", help="直接运行时传入最新 snapshot 的 gestureFrameToken；agent-run 自动绑定")
    pointer_run.add_argument("--no-wait", action="store_true", help="只返回任务 ID，用 status 查询、cancel 取消")
    pointer_status = gesture.add_parser("status", help="查询能力、视口状态或指定任务")
    pointer_status.add_argument("--job-id")
    pointer_focus = gesture.add_parser("focus", help="仅在已授权且 Unity 已在前台时选中现有主 Game 标签")
    pointer_focus.add_argument("--confirm", action="store_true", help="确认执行一次标签聚焦，不会发送玩家输入")
    pointer_cancel = gesture.add_parser("cancel", help="取消指定任务并释放输入")
    pointer_cancel.add_argument("--job-id", required=True)

    vision = subparsers.add_parser("vision", help="本机无模型的持续 Game View 视觉控制")
    _add_project_option(vision)
    vision_commands = vision.add_subparsers(dest="vision_command", required=True)
    vision_run = vision_commands.add_parser("run", help="创建独立会话，由本机 OpenCV 追踪并驱动真实指针")
    vision_run.add_argument("--vision-python", required=True, type=Path, help="已经安装 OpenCV 的隔离 Python")
    vision_run.add_argument("--profile", required=True, type=Path, help="明确授权的匹配 ROI、阈值与持续时限 JSON")
    vision_run.add_argument("--template", required=True, type=Path, help="明确指定用于定位的视觉模板")
    vision_run.add_argument("--timeout", default=8, type=float, help="等待首次目标出现的秒数（1–60）")
    vision_run.add_argument("--watch", action="store_true", help="为本次运行启动只读监看页，并先打印访问链接")
    vision_run.add_argument("--record-evidence", action="store_true", help="保留少量动作元数据供回看，不保存画面")

    watch = subparsers.add_parser("watch", help="在本机浏览器监看指定会话，或回看历史步骤")
    _add_project_option(watch)
    watch.add_argument("--session-id", help="固定 Agent 或 Scenario 会话；不指定则打开项目最近记录")
    watch.add_argument("--port", type=int, default=0, help="本机端口；默认随机分配")
    watch.add_argument("--realtime", action="store_true", help="启用会话专属的只读实时 Game View 预览")

    runs = subparsers.add_parser("runs", help="统一查询 Agent、Scenario、UTF 和 Midscene 运行记录")
    _add_project_option(runs)
    run_records = runs.add_subparsers(dest="runs_command", required=True)
    runs_list = run_records.add_parser("list", help="按时间列出本机运行")
    runs_list.add_argument("--kind", choices=("agent", "scenario", "utf", "midscene"))
    runs_list.add_argument("--limit", type=int, default=20, help="最多显示 1–200 条")
    runs_show = run_records.add_parser("show", help="查看失败步骤、截图及日志文件")
    runs_show.add_argument("key", metavar="KIND:ID")

    agent_run.add_parser(subparsers)

    scenario_validate = scenario_subparsers.add_parser(
        "validate",
        help="只做字段/结构校验，不连接 Bridge、不创建 session",
        formatter_class=_HelpFormatter,
    )
    scenario_validate.add_argument("file", metavar="FILE", help="scenario JSON 文件路径")

    scenario_from_recording = scenario_subparsers.add_parser(
        "from-recording",
        help="把 record 产出的 actions.jsonl 转成 scenario 草稿（不含断言）",
        formatter_class=_HelpFormatter,
    )
    scenario_from_recording.add_argument("actions_path", metavar="ACTIONS_JSONL", help="actions.jsonl 路径")
    scenario_from_recording.add_argument(
        "-o",
        "--output",
        metavar="PATH",
        help="写出草稿到指定文件；不给则只在 stdout 的 JSON 里返回 scenario 字段",
    )
    scenario_from_recording.add_argument(
        "--name",
        metavar="NAME",
        help="草稿的 scenario name（默认根据 recording-meta.json 的 sessionId 生成）",
    )

    skills = subparsers.add_parser(
        "skills",
        help="安装或更新内置 agent skills（目录形态）",
        description=(
            "把 CLI 内置的官方 skills（unityctl 参考手册、project skill creator）"
            f"安装到项目的 skills 目录，默认 {DEFAULT_SKILLS_DIRNAME}/。"
        ),
        formatter_class=_HelpFormatter,
    )
    _add_project_option(skills)
    skills_subparsers = skills.add_subparsers(
        dest="skills_command",
        required=True,
        title="子命令",
        metavar="SUBCOMMAND",
    )
    skills_init = skills_subparsers.add_parser(
        "init",
        help="安装 skills（目录已存在时不覆盖）",
        formatter_class=_HelpFormatter,
    )
    skills_update = skills_subparsers.add_parser(
        "update",
        help="把 skills 刷新为当前 CLI 版本内置内容（有差异时整目录覆盖；无差异返回 up_to_date；未安装则直接安装）",
        formatter_class=_HelpFormatter,
    )
    for sub in (skills_init, skills_update):
        sub.add_argument(
            "--target",
            metavar="PATH",
            default=None,
            help=(
                "skills 根目录；相对路径基于 Unity 项目根目录解析，也可用绝对路径"
                f"（默认 {DEFAULT_SKILLS_DIRNAME}）"
            ),
        )

    test = subparsers.add_parser("test", help="运行 Unity Test Framework 并查询任务结果")
    _add_project_option(test)
    test_commands = test.add_subparsers(dest="test_command", required=True)
    test_run = test_commands.add_parser("run", help="启动独立 Unity 进程并等待 UTF 完成")
    test_run.add_argument("--mode", choices=("EditMode", "PlayMode"), required=True)
    test_run.add_argument("--filter", help="Unity -testFilter 表达式")
    test_run.add_argument("--job-id", help="预先指定任务 ID，供另一个进程查询")
    test_run.add_argument("--timeout", type=float, default=900, help="超时（秒）")
    test_run.add_argument("--unity", type=Path, help="临时覆盖 Unity Editor 路径")
    test_status = test_commands.add_parser("status", help="读取已开始的任务或最终报告")
    test_status.add_argument("job_id")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.project_path = getattr(args, "project_path", None) or args.global_project_path

    try:
        payload = dispatch(args)
        print_json(payload)
        return 0 if payload.get("ok", True) else 1
    except (CliError, BridgeClientError, DiscoveryError, ConfigError, ValueError) as exc:
        # 信封统一：CLI 自身产生的错误也使用 message 字段，与 Bridge 的
        # {"ok", "code", "message"} 响应结构一致（历史上曾用 "error"，破坏性变更）。
        payload = {"ok": False, "code": _error_code(exc), "message": str(exc)}
        if isinstance(exc, CliError):
            payload.update(exc.extra)
        print_json(payload, stream=sys.stderr)
        return 1


def dispatch(args: argparse.Namespace) -> dict[str, Any]:
    handlers = {
        "init": cmd_init,
        "plugins": cmd_plugins,
        "config": cmd_config,
        "status": cmd_status,
        "play": cmd_play,
        "stop": cmd_stop,
        "pause": cmd_pause,
        "resume": cmd_resume,
        "open-scene": cmd_open_scene,
        "start": cmd_start,
        "logs": cmd_logs,
        "errors": cmd_errors,
        "summary": cmd_summary,
        "refresh": cmd_refresh,
        "doctor": cmd_doctor,
        "build": cmd_build,
        "test": cmd_test,
        "watch": cmd_watch,
        "vision": cmd_vision,
        "agent-run": cmd_agent_run,
        "runs": cmd_runs,
        "build-size": cmd_build_size,
        "health": cmd_health,
        "ui-index": cmd_ui_index,
        "hierarchy": cmd_hierarchy,
        "snapshot": cmd_snapshot,
        "hit-test": cmd_hit_test,
        "click": cmd_click,
        "click-at": cmd_click_at,
        "input": cmd_input,
        "set-value": cmd_set_value,
        "long-press": cmd_long_press,
        "drag": cmd_drag,
        "game-view-gesture": cmd_game_view_gesture,
        "gameplay": cmd_gameplay,
        "record": cmd_record,
        "profile": cmd_profile,
        "scenario": cmd_scenario,
        "skills": cmd_skills,
    }
    handler = handlers.get(args.command)
    if handler is None:
        raise CliError("not_found", f"unsupported command: {args.command}")
    return handler(args)


def cmd_plugins(args: argparse.Namespace) -> dict[str, Any]:
    try:
        path, created = init_midscene_config(Path.home())
    except (OSError, RuntimeError) as exc:
        raise CliError("plugin_config_unwritable", f"无法初始化 Midscene 配置：{exc}") from exc
    return {
        "ok": True,
        "code": "ok",
        "plugin": args.plugin,
        "created": created,
        "configPath": str(path),
        "message": (
            "已创建模板，请填写 baseUrl、modelName 和 modelFamily；"
            "protocol 可选 openai-chat（默认）或 openai-responses"
            if created else "已保留现有配置"
        ),
    }


def cmd_init(args: argparse.Namespace) -> dict[str, Any]:
    project = find_unity_project_root(args.project_path or Path.cwd())
    if not args.yes:
        confirm_init(project, force=args.force)
    result = init_project_config(
        project_path=project,
        unity_path=args.unity_path,
        unity_version=args.unity_version,
        preferred_port=args.preferred_port,
        default_scene=args.default_scene,
        force=args.force,
    )

    package_ref = args.package_ref or default_bridge_package_ref(__version__)
    package_action, package_installed = _handle_bridge_package_install(
        project=result.project_path,
        package_ref=package_ref,
        install=args.install_package,
        skip=args.no_install_package,
        assume_yes=args.yes,
    )

    next_steps = [
        "Edit .unity-agent/config.local.json and set unityExecutablePath",
        "Run unityctl config validate",
        "Run unityctl start",
    ]
    if not package_installed:
        next_steps.insert(
            0,
            f"Add {UNITY_AGENT_BRIDGE_PACKAGE_ID} to Packages/manifest.json "
            "(or rerun unityctl init --install-package)",
        )

    return {
        "ok": True,
        "code": "ok",
        "projectPath": str(result.project_path),
        "configPath": str(result.config_path),
        "localConfigPath": str(result.local_config_path),
        "preferredPort": result.preferred_port,
        "packageInstalled": package_installed,
        "packageAction": package_action,
        "packageRef": package_ref if package_action == "installed" else None,
        "alreadyInitialized": bool(result.kept_paths),
        "createdPaths": [str(path) for path in result.created_paths],
        "keptPaths": [str(path) for path in result.kept_paths],
        "updatedIgnore": result.updated_ignore,
        "nextSteps": next_steps,
    }


def _handle_bridge_package_install(
    project: Path,
    package_ref: str,
    install: bool,
    skip: bool,
    assume_yes: bool,
) -> tuple[str, bool]:
    """检测 Packages/manifest.json 中的 bridge 包依赖，按需写入。

    返回 (packageAction, packageInstalled)。packageAction 取值：
    already_installed / installed / declined / skipped。
    """
    if is_bridge_package_installed(project):
        return "already_installed", True
    if skip:
        return "skipped", False
    if not install:
        # 未显式指定时：交互终端里询问用户；非交互（含 --yes）不擅自改 manifest。
        if assume_yes or not sys.stdin.isatty():
            return "skipped", False
        if not confirm_install_package(project, package_ref):
            return "declined", False
    manifest_path = install_bridge_package(project, package_ref)
    print(f"已写入 {manifest_path}", file=sys.stderr)
    return "installed", True


def cmd_config(args: argparse.Namespace) -> dict[str, Any]:
    if args.config_command == "validate":
        project = find_unity_project_root(args.project_path or Path.cwd())
        result = validate_project_config(project)
        return {
            "ok": result.ok,
            "code": "ok" if result.ok else "invalid_request",
            "projectPath": str(result.project_path),
            "errors": [
                {"field": issue.field, "message": issue.message} for issue in result.errors
            ],
            "warnings": [
                {"field": issue.field, "message": issue.message} for issue in result.warnings
            ],
        }

    effective = resolve_effective_config(project_path=args.project_path)
    if args.config_command == "show":
        return {
            "ok": True,
            "code": "ok",
            "projectPath": str(effective.project_path),
            "preferredPort": effective.preferred_port,
            "unityVersion": effective.unity_version,
            "unityExecutablePath": (
                str(effective.unity_executable_path)
                if effective.unity_executable_path
                else None
            ),
            "defaultScene": effective.default_scene,
            "timeouts": {
                "playSeconds": effective.timeouts.play_seconds,
                "stopSeconds": effective.timeouts.stop_seconds,
                "startEditorSeconds": effective.timeouts.start_editor_seconds,
            },
            "sources": {
                "projectConfig": str(effective.project_config_path),
                "localConfig": str(effective.local_config_path),
            },
        }
    if args.config_command == "set-local":
        payload = read_json(effective.local_config_path)
        payload[args.key] = args.value
        write_json(effective.local_config_path, payload)
        return {"ok": True, "code": "ok", args.key: args.value}

    raise CliError("not_found", f"unsupported config command: {args.config_command}")


def cmd_status(args: argparse.Namespace) -> dict[str, Any]:
    project_path = args.project_path or Path.cwd()
    info = discover(project_path)
    client = BridgeClient(info.base_url, info.token)
    return client.get_status()


def cmd_pause(args: argparse.Namespace) -> dict[str, Any]:
    project_path = args.project_path or Path.cwd()
    info = discover(project_path)
    client = BridgeClient(info.base_url, info.token)
    return client.post("pause")


def cmd_resume(args: argparse.Namespace) -> dict[str, Any]:
    project_path = args.project_path or Path.cwd()
    info = discover(project_path)
    client = BridgeClient(info.base_url, info.token)
    return client.post("resume")


def cmd_open_scene(args: argparse.Namespace) -> dict[str, Any]:
    project_path = args.project_path or Path.cwd()
    info = discover(project_path)
    client = BridgeClient(info.base_url, info.token)
    return client.open_scene(args.scene_path)


def cmd_play(args: argparse.Namespace) -> dict[str, Any]:
    effective = resolve_effective_config(project_path=args.project_path)
    scene_path = args.scene_path or effective.default_scene
    timeout_seconds = (
        args.timeout if args.timeout is not None else effective.timeouts.play_seconds
    )

    info = discover(effective.project_path)
    client = BridgeClient(info.base_url, info.token)
    status = client.get_status()

    # 正在编译/更新时先等它结束，再基于最新状态判断编译结果：
    # 此刻的 compilationSucceeded 是上一轮编译的陈旧值，直接快速失败会误杀正在修复的编译。
    if status.get("editorState") in {"compiling", "updating"}:
        try:
            wait_result = poll_until(
                effective.project_path,
                predicate=lambda current: current.get("editorState") not in {"compiling", "updating"},
                timeout_seconds=timeout_seconds,
                initial_info=info,
            )
        except ConvergenceTimeout as exc:
            raise CliError("timeout", "等待 Unity 编译或资源更新完成超时") from exc
        except ConvergenceEditorExited as exc:
            raise CliError("editor_exited", str(exc)) from exc
        status = wait_result.status
        info, client = _refresh_client(info, client, wait_result.info)

    if not status.get("compilationSucceeded", True):
        raise CliError(
            "compilation_failed",
            "Unity 项目当前存在编译错误，无法进入 Play Mode",
            extra={"compilationErrors": status.get("compilationErrors", [])},
        )

    session = None
    if args.session_name:
        session = create_session(
            project_path=effective.project_path,
            name=args.session_name,
            scene_path=scene_path,
            trigger=args.trigger,
            task=args.task,
            created_at=utc_now(),
            editor_pid=info.pid,
            unity_version=info.unity_version,
        )
        client.start_session(session.session_id, str(session.session_path))

    try:
        if scene_path:
            open_scene_response = client.post("open-scene", {"scenePath": scene_path})
            if not open_scene_response.get("ok", False):
                raise CliError(
                    open_scene_response.get("code", "invalid_request"),
                    open_scene_response.get("message", "打开场景失败"),
                )
            if not args.no_wait:
                scene_result = poll_until(
                    effective.project_path,
                    predicate=lambda current: current.get("activeScenePath") == scene_path,
                    timeout_seconds=timeout_seconds,
                    initial_info=info,
                )
                info, client = _refresh_client(info, client, scene_result.info)

        request_time = utc_now().replace(microsecond=0)
        play_response = client.post("play")
        if not play_response.get("ok", False) and play_response.get("code") != "already_playing":
            raise CliError(
                play_response.get("code", "internal_error"),
                play_response.get("message", "进入 Play Mode 失败"),
            )

        def predicate(current_status: dict[str, Any]) -> bool:
            editor_state = current_status.get("editorState")
            if editor_state == "playing":
                return True
            if editor_state in {"enteringPlay", "compiling", "updating"}:
                return False
            if editor_state == "idle":
                finished_at = current_status.get("compilationFinishedAt") or ""
                if (
                    finished_at
                    and not current_status.get("compilationSucceeded", True)
                    and parse_utc_timestamp(finished_at) >= request_time
                ):
                    raise ConvergenceFailed("compilation_failed", status=current_status)
            return False

        if args.no_wait:
            payload: dict[str, Any] = {
                "ok": True,
                "code": play_response.get("code", "ok"),
                "play": play_response,
            }
            if session is not None:
                update_session_status(session.session_path, "running", started_at=format_time(utc_now()))
                payload["sessionId"] = session.session_id
                payload["sessionPath"] = str(session.session_path)
            return payload

        poll_result = poll_until(
            effective.project_path,
            predicate=predicate,
            timeout_seconds=timeout_seconds,
            initial_info=info,
        )
    except CliError as exc:
        if session is not None:
            _abort_bridge_session(client)
            _finalize_failed_session(session.session_path, effective.project_path, exc.code)
        raise
    except ConvergenceFailed as exc:
        if session is not None:
            _abort_bridge_session(client)
            _finalize_failed_session(session.session_path, effective.project_path, exc.reason)
        raise CliError(
            exc.reason,
            "编译失败，无法进入 Play Mode" if exc.reason == "compilation_failed" else exc.reason,
            extra={"compilationErrors": (exc.status or {}).get("compilationErrors", [])},
        ) from exc
    except ConvergenceTimeout as exc:
        if session is not None:
            _abort_bridge_session(client)
            _finalize_failed_session(session.session_path, effective.project_path, "timeout")
        raise CliError("timeout", "等待进入 Play Mode 超时") from exc
    except ConvergenceEditorExited as exc:
        if session is not None:
            _finalize_failed_session(session.session_path, effective.project_path, "editor_exited")
        raise CliError("editor_exited", str(exc)) from exc

    payload: dict[str, Any] = {"ok": True, "code": "ok", "status": poll_result.status}
    if session is not None:
        update_session_status(session.session_path, "running", started_at=format_time(utc_now()))
        payload["sessionId"] = session.session_id
        payload["sessionPath"] = str(session.session_path)
    return payload


def cmd_stop(args: argparse.Namespace) -> dict[str, Any]:
    effective = resolve_effective_config(project_path=args.project_path)
    timeout_seconds = (
        args.timeout if args.timeout is not None else effective.timeouts.stop_seconds
    )

    info = discover(effective.project_path)
    client = BridgeClient(info.base_url, info.token)

    session_path = None
    if args.session_path or args.latest:
        session_path = resolve_session_path(args, effective.project_path)

    stop_response = client.post("stop")
    if not stop_response.get("ok", False) and stop_response.get("code") != "already_stopped":
        raise CliError(
            stop_response.get("code", "internal_error"),
            stop_response.get("message", "退出 Play Mode 失败"),
        )

    result: dict[str, Any] = {"ok": True, "code": stop_response.get("code", "ok"), "stop": stop_response}

    if not args.no_wait:
        try:
            poll_result = poll_until(
                effective.project_path,
                predicate=lambda current: current.get("editorState") == "idle",
                timeout_seconds=timeout_seconds,
                initial_info=info,
            )
            result["status"] = poll_result.status
            info, client = _refresh_client(info, client, poll_result.info)
        except ConvergenceTimeout as exc:
            if session_path is not None:
                _abort_bridge_session(client)
                _finalize_failed_session(session_path, effective.project_path, "timeout")
            raise CliError("timeout", "等待退出 Play Mode 超时") from exc
        except ConvergenceEditorExited as exc:
            if session_path is not None:
                _finalize_failed_session(session_path, effective.project_path, "editor_exited")
            raise CliError("editor_exited", str(exc)) from exc

    if not getattr(args, "keep_console_session", False):
        end_response = client.end_session()
        result["sessionEnd"] = end_response

    if session_path is not None:
        update_session_status(session_path, "stopped", ended_at=format_time(utc_now()))
        summary_payload = build_summary(session_path, load_log_rules(effective.project_path))
        write_summary(session_path, summary_payload)
        result["summary"] = summary_payload

    return result


def cmd_start(args: argparse.Namespace) -> dict[str, Any]:
    effective = resolve_effective_config(project_path=args.project_path, unity_path=args.unity_path)
    project_path = effective.project_path

    info: BridgeInfo | None = None
    try:
        candidate = discover(project_path)
        BridgeClient(candidate.base_url, candidate.token).get_status()
        info = candidate
    except (DiscoveryError, BridgeClientError):
        info = None

    if info is not None:
        return {
            "ok": True,
            "code": "already_running",
            "pid": info.pid,
            "projectPath": str(project_path),
            "unityExecutablePath": (
                str(effective.unity_executable_path)
                if effective.unity_executable_path
                else None
            ),
            "logFile": None,
            "bridgeReady": True,
            "bridgeUrl": info.base_url,
            "unityVersion": info.unity_version,
        }

    if is_unity_project_locked(project_path):
        raise CliError(
            "editor_already_running",
            "检测到该 Unity 项目已被另一个 Editor 实例占用（Temp/UnityLockfile），"
            "但 Bridge 尚未就绪，可能卡在多实例提示框或正在握手中。"
            "请先处理已有的 Unity 窗口（关闭弹窗或退出该实例）后再运行 unityctl start。",
        )

    unity_executable = effective.unity_executable_path
    if unity_executable is None:
        raise CliError(
            "invalid_request",
            "Unity executable path is required. 请编辑 .unity-agent/config.local.json 或运行 "
            'unityctl config set-local unityExecutablePath "..."',
        )
    log_file = (
        Path(args.log_file).expanduser()
        if args.log_file
        else effective.project_path / ".unity-agent" / "unity-editor.log"
    )
    log_file.parent.mkdir(parents=True, exist_ok=True)
    process = start_editor(str(unity_executable), effective.project_path, log_file)

    payload: dict[str, Any] = {
        "ok": True,
        "code": "ok",
        "pid": process.pid,
        "projectPath": str(effective.project_path),
        "unityExecutablePath": str(unity_executable),
        "logFile": str(log_file),
        "bridgeReady": False,
    }

    if not args.no_wait:
        handshake_info = wait_for_handshake(
            effective.project_path,
            expected_pid=process.pid,
            timeout_seconds=effective.timeouts.start_editor_seconds,
        )
        payload["bridgeReady"] = True
        payload["bridgeUrl"] = handshake_info.base_url
        payload["unityVersion"] = handshake_info.unity_version

    return payload


def _captured_console(session_path: Path) -> dict[str, Any]:
    try:
        events = read_events(session_path)
    except (OSError, ValueError):
        events = []
    return console_status(session_path, events)


def cmd_logs(args: argparse.Namespace) -> dict[str, Any]:
    project_path = _resolve_optional_project(args)
    session_path = resolve_session_path(args, project_path)
    rows = read_jsonl(session_path / "unity-console.jsonl")
    # line 是该条日志在 unity-console.jsonl 中的 1-based 行号，
    # 过滤后仍保留，便于回到完整日志中查看前后上下文。
    numbered = [{"line": index, **row} for index, row in enumerate(rows, start=1)]

    filtered = numbered
    if not args.include_events:
        filtered = [row for row in filtered if row.get("type") != "BridgeEvent"]
    if args.run is not None:
        filtered = [row for row in filtered if row.get("runIndex") == args.run]
    if args.grep:
        needle = args.grep.lower()
        filtered = [
            row for row in filtered if needle in str(row.get("message", "")).lower()
        ]
    if args.types:
        wanted = {item.strip().lower() for item in args.types.split(",") if item.strip()}
        filtered = [
            row for row in filtered if str(row.get("type", "")).lower() in wanted
        ]
    if args.after_sequence is not None:
        filtered = [
            row
            for row in filtered
            if isinstance(row.get("sequence"), int)
            and row["sequence"] > args.after_sequence
        ]

    return {
        "ok": True,
        "code": "ok",
        "consoleCapture": _captured_console(session_path),
        "totalCount": len(numbered),
        "matchedCount": len(filtered),
        "logs": filtered[-args.limit :],
    }


def cmd_errors(args: argparse.Namespace) -> dict[str, Any]:
    project_path = _resolve_optional_project(args)
    session_path = resolve_session_path(args, project_path)
    rules = load_log_rules(project_path)
    rows = read_jsonl(session_path / "unity-console.jsonl")
    problems = []
    for line, row in enumerate(rows, start=1):
        severity = classify_log(row, rules)
        if severity in {"problem", "blocking"}:
            problems.append({"line": line, **row, "severity": severity})
    return {"ok": True, "code": "ok", "errors": problems, "consoleCapture": _captured_console(session_path)}


def cmd_summary(args: argparse.Namespace) -> dict[str, Any]:
    project_path = _resolve_optional_project(args)
    session_path = resolve_session_path(args, project_path)
    summary_path = session_path / "summary.json"
    payload = json.loads(summary_path.read_text(encoding="utf-8"))
    payload.setdefault("ok", True)
    return payload


def cmd_refresh(args: argparse.Namespace) -> dict[str, Any]:
    effective = resolve_effective_config(project_path=args.project_path)
    timeout_seconds = (
        args.timeout if args.timeout is not None else effective.timeouts.play_seconds
    )

    info = discover(effective.project_path)
    client = BridgeClient(info.base_url, info.token)
    refresh_response = client.refresh()
    if not refresh_response.get("ok", False):
        raise CliError(
            refresh_response.get("code", "internal_error"),
            refresh_response.get("message", "触发 refresh 失败"),
        )

    try:
        poll_result = poll_until(
            effective.project_path,
            predicate=lambda current: current.get("editorState") not in {"compiling", "updating"},
            timeout_seconds=timeout_seconds,
            initial_info=info,
        )
    except ConvergenceTimeout as exc:
        raise CliError("timeout", "等待编译完成超时") from exc
    except ConvergenceEditorExited as exc:
        raise CliError("editor_exited", str(exc)) from exc

    status = poll_result.status
    return {
        "ok": True,
        "code": "ok",
        "compilationSucceeded": status.get("compilationSucceeded", True),
        "compilationErrors": status.get("compilationErrors", []),
        "editorState": status.get("editorState"),
    }


def cmd_hierarchy(args: argparse.Namespace) -> dict[str, Any]:
    project_path = args.project_path or Path.cwd()
    info = discover(project_path)
    client = BridgeClient(info.base_url, info.token)
    _require_capability(client, "hierarchy")

    if args.hierarchy_command == "roots":
        return client.hierarchy_roots()

    if args.hierarchy_command == "tree":
        return client.hierarchy_tree(
            path=args.path,
            scene=args.scene,
            depth=args.depth,
            pageSize=args.page_size,
            cursor=args.cursor,
        )

    if args.hierarchy_command == "find":
        return client.hierarchy_find(
            name=args.name,
            nameContains=args.nameContains,
            nameRegex=args.nameRegex,
            pathGlob=args.pathGlob,
            component=args.component,
            interface=args.interface,
            missingScript=args.missingScript,
            tag=args.tag,
            layer=args.layer,
            under=args.under,
            scene=args.scene,
            active=args.active,
            textContains=args.textContains,
            where=args.where,
            sortBy=args.sortBy,
            order="desc" if args.desc else None,
            countOnly=args.countOnly,
            pageSize=args.page_size,
            cursor=args.cursor,
        )

    if args.hierarchy_command == "ancestors":
        return client.hierarchy_ancestors(path=args.path, scene=args.scene, component=args.component)

    if args.hierarchy_command == "inspect":
        return client.hierarchy_inspect(path=args.path, scene=args.scene)

    raise CliError("not_found", f"unsupported hierarchy command: {args.hierarchy_command}")


def cmd_ui_index(args: argparse.Namespace) -> dict[str, Any]:
    project = find_unity_project_root(args.project_path or Path.cwd())
    try:
        root = ui_index.validate_root(args.root)
        if args.ui_index_action == "find":
            return ui_index.find(project, root, args.query, args.component_type,
                                 args.alias, args.control_id, args.limit)
        if args.ui_index_action == "annotate":
            return ui_index.annotate(project, root, args.control_id, args.alias,
                                     args.purpose, args.origin, args.evidence)
        if args.ui_index_action in {"bind", "resolve", "click"}:
            route = f"ui-index/{args.ui_index_action}"
            info = discover(project)
            client = BridgeClient(info.base_url, info.token)
            require_bridge_route(client, "ui-index", "POST", route)
            request = ui_index.runtime_binding(project, root, args)
            try:
                reply = client.post(route, request)
            except BridgeClientError as exc:
                if not exc.body:
                    raise
                raise CliError(exc.code, str(exc), _ui_index_failure_details(exc.body)) from exc
            if not reply.get("ok"):
                raise CliError(reply.get("code", "ui_index_runtime_failed"),
                               reply.get("message", "运行态 UI 定位失败"),
                               _ui_index_failure_details(reply))
            return reply
        if not math.isfinite(args.timeout) or not 0 < args.timeout <= 900:
            raise CliError("invalid_argument", "UI 同步超时必须大于 0 且不超过 900 秒")
        revision, known = ui_index.snapshot(project, root)
        if args.full:
            known = {}
        info = discover(project)
        client = BridgeClient(info.base_url, info.token)
        require_bridge_route(client, "ui-index", "POST", "ui-index/scan")
        reply = client.post("ui-index/scan", {"root": root, "known": known})
        if not reply.get("ok"):
            raise CliError(reply.get("code", "ui_index_scan_failed"),
                           reply.get("message", "无法启动 UI Prefab 扫描"))
        job_id = reply.get("jobId")
        if not isinstance(job_id, str) or not ui_index.JOB_ID.fullmatch(job_id):
            raise CliError("ui_index_scan_invalid", "Bridge 返回无效的扫描任务 ID")
        # Small incremental scans often finish in one editor tick. Do not impose
        # the generic 500 ms sampling interval on every successful quick sync.
        job = wait_for_job(project, job_id, timeout_seconds=args.timeout, poll_interval=0.1, initial_info=info)
        return ui_index.import_snapshot(project, root, revision, known, job_id, job.get("result"))
    except ui_index.UiIndexError as exc:
        raise CliError(exc.code, str(exc)) from exc
    except JobFailed as exc:
        raise CliError(exc.job.get("errorCode") or "ui_index_scan_failed", str(exc)) from exc
    except JobTimeout as exc:
        raise CliError("timeout", str(exc)) from exc
    except JobEditorExited as exc:
        raise CliError("editor_exited", str(exc)) from exc
    except OSError as exc:
        raise CliError("ui_index_io_error", str(exc)) from exc


def _ui_index_failure_details(reply: dict[str, Any]) -> dict[str, Any]:
    details: dict[str, Any] = {}
    if isinstance(reply.get("blockedBy"), str):
        details["blockedBy"] = reply["blockedBy"]
    names = ("pointerEnter", "pointerDown", "pointerUp", "pointerClick", "pointerExit")
    events = reply.get("events")
    if isinstance(events, list) and len(events) <= len(names) and all(event in names for event in events):
        details["events"] = events
    return details


def cmd_snapshot(args: argparse.Namespace) -> dict[str, Any]:
    project_path = args.project_path or Path.cwd()
    info = discover(project_path)
    client = BridgeClient(info.base_url, info.token)
    _require_capability(client, "capture")

    start_response = client.capture_screenshot(
        reason=args.reason,
        max_long_edge=args.max_long_edge,
        target_directory=args.target_directory,
        annotate=bool(getattr(args, "annotate", False)),
    )
    if not start_response.get("ok", False):
        raise CliError(
            start_response.get("code", "internal_error"),
            start_response.get("message", "启动截图 job 失败"),
        )

    job_id = start_response.get("jobId")
    try:
        job = wait_for_job(project_path, job_id, timeout_seconds=args.timeout, initial_info=info)
    except JobFailed as exc:
        raise CliError(
            exc.job.get("errorCode", "capture_failed"),
            exc.job.get("errorMessage", "截图失败"),
        ) from exc
    except JobTimeout as exc:
        raise CliError("timeout", str(exc)) from exc
    except JobEditorExited as exc:
        raise CliError("editor_exited", str(exc)) from exc

    result = job.get("result") or {}
    response = {
        "ok": True,
        "code": "ok",
        "jobId": job_id,
        "path": result.get("path"),
        "width": result.get("width"),
        "height": result.get("height"),
    }
    for key in (
        "annotatedPath",
        "annotationsPath",
        "coordinateSpace",
        "agentImageAccess",
        "referenceScreen",
        "gestureFrameToken",
        "scale",
        "annotationMeta",
    ):
        if key in result:
            response[key] = result[key]
    return response


def cmd_hit_test(args: argparse.Namespace) -> dict[str, Any]:
    project_path = args.project_path or Path.cwd()
    info = discover(project_path)
    client = BridgeClient(info.base_url, info.token)
    require_bridge_route(client, "capture", "POST", "capture/hit-test")
    return client.capture_hit_test(
        x=args.x,
        y=args.y,
        image_width=args.image_width,
        image_height=args.image_height,
    )


def cmd_click_at(args: argparse.Namespace) -> dict[str, Any]:
    dimensions = (args.image_width, args.image_height, args.reference_width, args.reference_height)
    if not all(0 < dim <= 2**31 - 1 for dim in dimensions) or not (
        0 <= args.x < args.image_width and 0 <= args.y < args.image_height
    ):
        raise CliError("invalid_argument", "尺寸必须为正整数，坐标必须位于截图内")
    project_path = args.project_path or Path.cwd()
    info = discover(project_path)
    client = BridgeClient(info.base_url, info.token)
    require_bridge_route(client, "interaction", "POST", "interaction/click-at")
    return client.interaction_click_at(
        x=args.x,
        y=args.y,
        image_width=args.image_width,
        image_height=args.image_height,
        reference_width=args.reference_width,
        reference_height=args.reference_height,
    )


def cmd_click(args: argparse.Namespace) -> dict[str, Any]:
    project_path = args.project_path or Path.cwd()
    info = discover(project_path)
    client = BridgeClient(info.base_url, info.token)
    _require_capability(client, "interaction")
    return client.interaction_click(path=args.path, force=args.force, scene=args.scene)


def cmd_input(args: argparse.Namespace) -> dict[str, Any]:
    text = args.text
    env = getattr(args, "text_env", None)
    if env is not None:
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", env) is None or env not in os.environ:
            raise CliError("input_environment_missing", "输入所需的本机环境变量不存在或名称无效")
        text = os.environ[env]
    project_path = args.project_path or Path.cwd()
    info = discover(project_path)
    client = BridgeClient(info.base_url, info.token)
    _require_capability(client, "interaction")
    try:
        response = client.interaction_input(path=args.path, text=text, submit=args.submit, scene=args.scene)
    except BridgeClientError:
        if env is not None:
            raise CliError("input_failed", "Bridge 未确认输入；详情已脱敏") from None
        raise
    if env is not None:
        return {"ok": response.get("ok") is True,
                "code": "ok" if response.get("ok") is True else "input_failed"}
    return response


def cmd_set_value(args: argparse.Namespace) -> dict[str, Any]:
    project_path = args.project_path or Path.cwd()
    info = discover(project_path)
    client = BridgeClient(info.base_url, info.token)
    _require_capability(client, "interaction")
    value = _parse_value_arg(args.value)
    return client.interaction_set_value(path=args.path, value=value, component=args.component, scene=args.scene)


def cmd_long_press(args: argparse.Namespace) -> dict[str, Any]:
    return _wait_gesture_job(
        args,
        route_path="interaction/long-press",
        start_fn=lambda client: client.interaction_long_press(
            path=args.path,
            duration_seconds=args.duration_seconds,
            force=args.force,
            scene=args.scene,
        ),
    )


def cmd_drag(args: argparse.Namespace) -> dict[str, Any]:
    return _wait_gesture_job(
        args,
        route_path="interaction/drag",
        start_fn=lambda client: client.interaction_drag(
            path=args.path,
            delta_x=args.delta_x,
            delta_y=args.delta_y,
            duration_seconds=args.duration_seconds,
            steps=args.steps,
            force=args.force,
            scene=args.scene,
        ),
    )


def cmd_game_view_gesture(args: argparse.Namespace) -> dict[str, Any]:
    try:
        return game_view_gesture.run(args, find_unity_project_root(args.project_path or Path.cwd()))
    except (ValueError, OSError) as exc:
        raise CliError("invalid_argument", str(exc)) from exc


def _wait_gesture_job(args: argparse.Namespace, route_path: str, start_fn) -> dict[str, Any]:
    project_path = args.project_path or Path.cwd()
    info = discover(project_path)
    client = BridgeClient(info.base_url, info.token)
    require_bridge_route(client, "interaction", "POST", route_path)

    start_response = start_fn(client)
    if not start_response.get("ok", False):
        raise CliError(
            start_response.get("code", "internal_error"),
            start_response.get("message", "启动手势 job 失败"),
        )

    job_id = start_response.get("jobId")
    if not job_id:
        # 同步失败（例如 occluded）已直接返回
        return start_response

    try:
        timeout_seconds = (
            args.timeout
            if args.timeout is not None
            else max(
                DEFAULT_GESTURE_JOB_TIMEOUT_SECONDS,
                float(args.duration_seconds) + 6.0,
            )
        )
        job = wait_for_job(
            project_path,
            job_id,
            timeout_seconds=timeout_seconds,
            initial_info=info,
        )
    except JobFailed as exc:
        evidence = (exc.job or {}).get("result") or {}
        raise CliError(
            exc.job.get("errorCode", "internal_error"),
            exc.job.get("errorMessage", "手势失败"),
            extra=evidence if evidence else None,
        ) from exc
    except JobTimeout as exc:
        raise CliError("timeout", str(exc)) from exc
    except JobEditorExited as exc:
        raise CliError("editor_exited", str(exc)) from exc

    result = job.get("result") or {}
    return {
        "ok": True,
        "code": "ok",
        "jobId": job_id,
        **result,
    }


def cmd_gameplay(args: argparse.Namespace) -> dict[str, Any]:
    project_path = args.project_path or Path.cwd()
    info = discover(project_path)
    client = BridgeClient(info.base_url, info.token)
    _require_capability(client, "gameplay")

    if args.gameplay_command == "list":
        return client.gameplay_list()

    if args.gameplay_command == "invoke":
        try:
            parsed_args = json.loads(args.args) if args.args else {}
        except json.JSONDecodeError as exc:
            raise CliError("invalid_argument", f"--args 不是合法 JSON：{exc}") from exc
        if not isinstance(parsed_args, dict):
            raise CliError("invalid_argument", "--args 必须是 JSON 对象，例如 '{\"amount\": 100}'")
        return client.gameplay_invoke(args.name, parsed_args)

    raise CliError("not_found", f"unsupported gameplay command: {args.gameplay_command}")


def cmd_record(args: argparse.Namespace) -> dict[str, Any]:
    project_path = args.project_path or Path.cwd()
    info = discover(project_path)
    client = BridgeClient(info.base_url, info.token)
    _require_capability(client, "recording")

    if args.record_command == "start":
        target_directory = getattr(args, "target_directory", None)
        if getattr(args, "latest", False) or getattr(args, "session_path", None):
            if target_directory:
                raise CliError(
                    "invalid_argument", "--target-directory 与 --session-path/--latest 三选一"
                )
            session_path = resolve_session_path(args, project_path)
            target_directory = str(session_path / "artifacts")
        return client.recording_start(target_directory=target_directory)

    if args.record_command == "stop":
        return client.recording_stop()

    if args.record_command == "status":
        return client.recording_status()

    raise CliError("not_found", f"unsupported record command: {args.record_command}")


def cmd_profile(args: argparse.Namespace) -> dict[str, Any]:
    project_path = args.project_path or Path.cwd()
    info = discover(project_path)
    client = BridgeClient(info.base_url, info.token)
    _require_capability(client, "profiling")

    if args.profile_command == "start":
        target_directory = getattr(args, "target_directory", None)
        if getattr(args, "latest", False) or getattr(args, "session_path", None):
            if target_directory:
                raise CliError(
                    "invalid_argument", "--target-directory 与 --session-path/--latest 三选一"
                )
            session_path = resolve_session_path(args, project_path)
            target_directory = str(session_path / "artifacts")
        return client.profiling_start(target_directory=target_directory)

    if args.profile_command == "stop":
        return client.profiling_stop()

    if args.profile_command == "status":
        return client.profiling_status()

    raise CliError("not_found", f"unsupported profile command: {args.profile_command}")


def cmd_scenario(args: argparse.Namespace) -> dict[str, Any]:
    if args.scenario_command in {"validate-routes", "preview-routes", "run-routes"}:
        project = find_unity_project_root(args.project_path or Path.cwd())
        try:
            plan = scenario_routes.load_route_plan(project, args.file)
        except ScenarioValidationError as exc:
            raise CliError("invalid_scenario_routes", str(exc), extra={"errors": exc.errors}) from exc
        if args.scenario_command == "validate-routes":
            return {"ok": True, "code": "ok", "ruleId": plan.name, "ruleSchemaVersion": 1,
                    "branchIds": list(plan.scenarios)}
        if args.scenario_command == "preview-routes":
            info = discover(project)
            client = BridgeClient(info.base_url, info.token)
            scenario_routes.require_route_support(client, executing=False, clicking=False)
            observed = scenario_routes.observe_facts(plan, client)
            decision = scenario_routes.select_route(plan, observed, time.monotonic())
            return {"ok": decision["status"] == "selected",
                    "code": "ok" if decision["status"] == "selected" else "scenario_route_not_selected",
                    "routing": {"decision": decision}}
        return _cmd_scenario_run(args, plan)

    if args.scenario_command == "validate":
        scenario_data = load_scenario(args.file)
        errors = validate_scenario(scenario_data)
        return {"ok": not errors, "code": "ok" if not errors else "invalid_scenario", "errors": errors}

    if args.scenario_command == "from-recording":
        try:
            scenario_data = convert_recording_to_scenario(args.actions_path, name=args.name)
        except ScenarioValidationError as exc:
            raise CliError("invalid_scenario", str(exc), extra={"errors": exc.errors}) from exc
        payload: dict[str, Any] = {"ok": True, "code": "ok", "scenario": scenario_data}
        if args.output:
            output_path = Path(args.output).expanduser().resolve()
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(
                json.dumps(scenario_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            payload["outputPath"] = str(output_path)
        return payload

    if args.scenario_command == "run":
        return _cmd_scenario_run(args)

    raise CliError("not_found", f"unsupported scenario command: {args.scenario_command}")


def _cmd_scenario_run(args: argparse.Namespace, plan: scenario_routes.RoutePlan | None = None) -> dict[str, Any]:
    effective = resolve_effective_config(project_path=args.project_path)
    if plan is None:
        scenario_data = load_scenario(args.file)
        errors = validate_scenario(scenario_data)
        if errors:
            raise CliError("invalid_scenario", "; ".join(errors), extra={"errors": errors})
    else:
        scenario_data = {"name": plan.name}

    info = discover(effective.project_path)
    client = BridgeClient(info.base_url, info.token)
    if plan is not None:
        has_click = any(step["action"] == "indexed-click" for branch in plan.scenarios.values() for step in branch["steps"])
        scenario_routes.require_route_support(client, executing=True, clicking=has_click)

    capture_config = _load_capture_config(effective.project_path)
    session_name = args.session_name or scenario_data.get("name") or "scenario"
    session = create_session(
        project_path=effective.project_path,
        name=session_name,
        scene_path=None,
        trigger="scenario",
        task=scenario_data.get("description", ""),
        created_at=utc_now(),
        editor_pid=info.pid,
        unity_version=info.unity_version,
    )
    try:
        if plan is None:
            client.start_session(session.session_id, str(session.session_path))
        else:
            reply = client.post("session/start", {"sessionId": session.session_id, "sessionPath": str(session.session_path),
                                                   "requireIdleSession": True})
            if not isinstance(reply, dict) or reply.get("ok") is not True or reply.get("sessionId") != session.session_id:
                raise BridgeClientError("无法验证条件路由会话已启动", code="scenario_session_unverified")
    except BridgeClientError as exc:
        mark_session_failed(session.session_path, exc.code)
        if plan is not None and exc.code != "session_busy":
            try:
                client.post("session/end", {"requiredSessionId": session.session_id})
            except BridgeClientError:
                pass
        raise
    update_session_status(session.session_path, "running", started_at=format_time(utc_now()))

    events = RunEvents(session.session_path) if getattr(args, "observe", False) else None
    ctx = ScenarioContext(
        client=client,
        session_path=session.session_path,
        event_sink=events.emit if events else None,
        observe_frames=getattr(args, "observe_frames", "all"),
        capture_config=capture_config,
        timeout_scale=args.timeout_scale,
        screenshot_target_directory=str(session.session_path / "artifacts"),
        job_wait_fn=lambda job_id, timeout_seconds, raise_on_failure: wait_for_job(
            effective.project_path,
            job_id,
            timeout_seconds=timeout_seconds,
            initial_info=info,
            raise_on_failure=raise_on_failure,
        ),
    )

    ctx.project_path = effective.project_path
    ctx.strict_ui = plan is not None
    ctx.click_session_id = session.session_id if plan is not None else None

    def close_session() -> dict[str, Any]:
        if plan is None:
            return client.end_session()
        return client.post("session/end", {"requiredSessionId": session.session_id})

    def abort_session() -> None:
        try:
            close_session()
        except BridgeClientError:
            pass

    try:
        if events:
            fields = {"name": session_name, "status": "running"}
            if plan is None:
                fields["stepsTotal"] = len(scenario_data["steps"])
            else:
                fields.update(kind="scenario-routes", ruleId=plan.name)
            events.emit("run-started", fields)
        if plan is None:
            result = run_scenario(scenario_data, ctx)
        else:
            route_started = ctx.now_fn()
            initial = scenario_routes.observe_facts(plan, client, ctx.now_fn)
            decision = scenario_routes.select_route(plan, initial, ctx.now_fn())
            branch = plan.scenarios.get(decision["branchId"])
            if events:
                events.emit("route-selected", {"routing": decision, "stepsTotal": len(branch["steps"]) if branch else 0})
            if branch is None:
                result = scenario_routes.rejected_result(plan.name, decision)
            else:
                recheck: dict[str, Any] = {}

                def guard() -> dict[str, Any] | None:
                    rejection = scenario_routes.guard_route(plan, initial, client, ctx.now_fn, recheck)
                    if events:
                        events.emit("route-rechecked", {"routing": recheck})
                    return rejection

                ctx.route_guard = guard
                result = run_scenario(branch, ctx)
                result["routing"] = {"decision": decision}
                if recheck:
                    result["routing"]["recheck"] = recheck
            result["routing"]["durationMs"] = round((ctx.now_fn() - route_started) * 1000)
    except KeyboardInterrupt as exc:
        if events:
            events.emit("run-finished", {"status": "interrupted", "code": "scenario_interrupted"})
        abort_session()
        _finalize_failed_session(session.session_path, effective.project_path, "scenario_interrupted")
        raise CliError("scenario_interrupted", "Scenario 已由调用者中断") from exc
    except ScenarioValidationError as exc:
        if events:
            events.emit("run-finished", {"status": "failed", "code": "invalid_scenario"})
        abort_session()
        _finalize_failed_session(session.session_path, effective.project_path, "invalid_scenario")
        raise CliError("invalid_scenario", "; ".join(exc.errors)) from exc
    except Exception as exc:  # noqa: BLE001 - 任何未预期异常都要保证 session 收尾落盘，而不是留下悬空 session
        if events:
            events.emit("run-finished", {"status": "failed", "code": "scenario_execution_error"})
        abort_session()
        _finalize_failed_session(session.session_path, effective.project_path, "scenario_execution_error")
        raise CliError("scenario_execution_error", str(exc)) from exc

    try:
        end_response = close_session()
    except BridgeClientError as exc:
        end_response = {"ok": False, "code": exc.code, "message": str(exc)}
    end_error = None
    if end_response.get("ok") is not True:
        end_error = end_response.get("code") or "scenario_session_end_failed"
        result["status"] = "failed"
        mark_session_failed(session.session_path, end_error)
    else:
        update_session_status(session.session_path, "stopped", ended_at=format_time(utc_now()))

    artifacts_dir = session.session_path / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    (artifacts_dir / "scenario-result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    summary_payload = build_summary(
        session.session_path, load_log_rules(effective.project_path), scenario_result=result
    )
    write_summary(session.session_path, summary_payload)
    if events:
        fields = {"status": result["status"]}
        if end_error:
            fields["code"] = end_error
        events.emit("run-finished", fields)

    return {
        "ok": result["status"] == "passed",
        "code": "ok" if result["status"] == "passed" else "scenario_failed",
        "sessionId": session.session_id,
        "sessionPath": str(session.session_path),
        "sessionEnd": end_response,
        "scenario": result,
        "summary": summary_payload,
        **({"watchCommand": watch_command(effective.project_path, session.session_id)} if events else {}),
    }


def _load_capture_config(project_path: Path) -> dict[str, Any]:
    config_path = Path(project_path) / ".unity-agent" / "config.json"
    payload = read_json(config_path)
    screenshot_config = ((payload.get("capture") or {}).get("screenshot") or {})
    return {
        "onAssertFailure": screenshot_config.get("onAssertFailure", True),
        "onScenarioStep": screenshot_config.get("onScenarioStep", True),
    }


def _parse_value_arg(raw: str) -> Any:
    """--value 优先按 JSON 解析（覆盖数字/布尔/对象/数组等 set-value 支持的形态）；
    不是合法 JSON 时退化为裸字符串透传给 Bridge，由 Bridge 侧按组件类型校验报错。"""
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def cmd_doctor(args: argparse.Namespace) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def add(name: str, passed: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": passed, "detail": detail})

    project_path: Path | None = None
    try:
        project_path = find_unity_project_root(args.project_path or Path.cwd())
        add("project_root", True, str(project_path))
    except ConfigError as exc:
        add("project_root", False, str(exc))

    effective = None
    if project_path is not None:
        try:
            effective = resolve_effective_config(project_path=project_path)
            add("config_json", True, str(effective.project_config_path))
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            add("config_json", False, str(exc))

    if effective is not None:
        executable = effective.unity_executable_path
        if executable is not None and executable.is_file():
            add("unity_executable_path", True, str(executable))
        else:
            add("unity_executable_path", False, str(executable) if executable else "未配置")

    reference = None
    if project_path is not None:
        try:
            reference = read_bridge_reference(project_path)
            add("upm_package_installed", reference is not None, UNITY_AGENT_BRIDGE_PACKAGE_ID)
        except (OSError, ValueError) as exc:
            add("upm_package_installed", False, str(exc))

    info: BridgeInfo | None = None
    if project_path is not None:
        try:
            info = read_bridge_info(project_path)
            add("bridge_json", True, str(bridge_info_path(project_path)))
        except DiscoveryError as exc:
            add("bridge_json", False, str(exc))

    bridge_reachable = False
    loaded_version = None
    capability_response = {}
    vision_readiness = None
    vision_requested = getattr(args, "realtime_vision", False)
    require_routes = list(args.require_route)
    if getattr(args, "scenario_routes", False):
        require_routes = list(dict.fromkeys(map(tuple, require_routes + list(scenario_routes.ROUTE_REQUIREMENTS))))
    if vision_requested:
        require_routes = list(dict.fromkeys(map(tuple, require_routes + REALTIME_VISION_REQUIREMENTS)))
    requested = bool(args.require_capability or require_routes)
    if info is not None:
        alive = is_pid_alive(info.pid)
        add("editor_pid_alive", alive, f"pid={info.pid}")
        if alive:
            try:
                client = BridgeClient(info.base_url, info.token)
                loaded_version = client.get_status().get("bridgeVersion")
                bridge_reachable = True
                add("bridge_reachable", True, info.base_url)
            except BridgeClientError as exc:
                add("bridge_reachable", False, str(exc))
            if bridge_reachable and requested:
                try:
                    capability_response = client.get_capabilities()
                    add("bridge_capabilities_query", True)
                except BridgeClientError as exc:
                    add("bridge_capabilities_query", False, str(exc))
                if vision_requested and all(item["state"] == "available" for item in
                                            check_requirements(capability_response, [], REALTIME_VISION_REQUIREMENTS)):
                    try:
                        vision_readiness = client.get("vision/v1/status")
                    except BridgeClientError:
                        vision_readiness = {"ready": False, "reason": "vision_status_unavailable"}
        else:
            add("bridge_reachable", False, "editor process not alive")

    if project_path is not None:
        locked = is_unity_project_locked(project_path)
        if bridge_reachable:
            add(
                "project_lock",
                True,
                f"项目由存活且可达的 Editor 进程持有（pid={info.pid}）",
            )
        elif locked:
            add(
                "project_lock",
                False,
                "检测到 Temp/UnityLockfile 被占用（或无法确认未被占用），但没有可达的 Bridge；"
                "Unity 可能卡在多实例提示框、正在启动/编译中，或锁文件权限异常。"
                "此时执行 unityctl start 会导致新实例卡死，建议先手动确认 Unity 窗口状态",
            )
        else:
            add("project_lock", True, "项目未被占用，可以运行 unityctl start")

    versions, warnings = version_report(reference, loaded_version)
    project_versions, project_warnings = project_version_report(project_path, args.skills_target)
    versions.update(project_versions)
    warnings.extend(project_warnings)
    requirements = check_requirements(capability_response, args.require_capability, require_routes)
    recheck = ["unityctl", "doctor"]
    if project_path is not None:
        recheck.extend(["--project", str(project_path)])
    if args.skills_target:
        recheck.extend(["--skills-target", args.skills_target])
    if vision_requested:
        recheck.append("--realtime-vision")
    for capability in args.require_capability:
        recheck.extend(["--require-capability", capability])
    for method, path in require_routes:
        recheck.extend(["--require-route", method, path])
    environment_ok = all(check["ok"] for check in checks)
    states = {check["state"] for check in requirements}
    code = "ok"
    if not environment_ok:
        code = "internal_error"
    elif "missing" in states:
        code = "bridge_capability_missing"
    elif "unverified" in states:
        code = "bridge_capability_unverified"
    elif vision_requested and (vision_readiness or {}).get("ready") is not True:
        code = "vision_not_ready"
    return {
        "ok": code == "ok",
        "code": code,
        "checks": checks,
        "versions": versions,
        "warnings": warnings,
        "requirements": requirements,
        "repairGuidance": repair_guidance(requirements, recheck) + realtime_vision_guidance(vision_readiness, recheck),
        **({"realtimeVision": vision_readiness} if vision_requested else {}),
    }


def cmd_runs(args: argparse.Namespace) -> dict[str, Any]:
    project = find_unity_project_root(args.project_path or Path.cwd())
    if args.runs_command == "list":
        if not 1 <= args.limit <= 200:
            raise CliError("invalid_argument", "--limit 必须在 1 至 200 之间")
        return {"ok": True, **list_runs(project, args.kind, args.limit)}
    try:
        # This command reads evidence; its own success is independent of the recorded result.
        return {"ok": True, "record": show_run(project, args.key)}
    except RunRecordError as exc:
        raise CliError("run_record_unavailable", str(exc)) from exc


def cmd_agent_run(args: argparse.Namespace) -> dict[str, Any]:
    project = find_unity_project_root(args.global_project_path or Path.cwd())
    try:
        return agent_run.run_agent(project, args, build_parser().parse_args, dispatch, lambda exc: {
            "ok": False, "code": _error_code(exc), "message": str(exc),
        })
    except (agent_run.AgentRunError, OSError) as exc:
        raise CliError("agent_run_unavailable", str(exc)) from exc


def cmd_watch(args: argparse.Namespace) -> dict[str, Any]:
    project = find_unity_project_root(args.project_path or Path.cwd())
    if not 0 <= args.port <= 65535:
        raise CliError("invalid_argument", "端口必须在 0 至 65535 之间")
    try:
        server, url = create_watch_server(project, args.port, args.session_id, realtime=args.realtime)
    except (OSError, ValueError) as exc:
        raise CliError("watch_unavailable", str(exc)) from exc
    with server:
        endpoint = ({"scope": "session", "sessionId": args.session_id} if args.session_id is not None else
                    {"scope": "project", "sessionUrlTemplate": url + "session/{sessionId}/"})
        print(json.dumps({"ok": True, "url": url, **endpoint}, ensure_ascii=False), flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return {"ok": True, "code": "ok", "status": "stopped"}


def _run_vision_worker(command, session_id, timeout):
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent.parent)}
    terminal = {}
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, env=env, start_new_session=True) as process:
        def response_reader():
            nonlocal terminal
            for line in process.stdout:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                if row.get("event") == "ready" and type(row.get("frameId")) is int:
                    print(json.dumps({"event": "vision_ready", "sessionId": session_id, "frameId": row["frameId"]},
                                     ensure_ascii=False), flush=True)
                if row.get("event") in ("control_result", "error"):
                    terminal = row

        reader = threading.Thread(target=response_reader, daemon=True)
        reader.start()
        try:
            exit_code = process.wait(timeout=timeout)
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            reader.join(timeout=1)
    return exit_code, terminal


def _preflight_vision_worker(python: Path) -> None:
    try:
        probe = subprocess.run([str(python), "-I", "-c",
                                "from unityctl.realtime_vision_worker import TemplateDetector; import cv2, numpy"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=15, check=False)
    except subprocess.TimeoutExpired as exc:
        raise CliError("vision_worker_preflight_timeout", "隔离 Python 未在 15 秒内完成依赖检查；未启动 Bridge 会话") from exc
    except OSError:
        probe = None
    if probe is None or probe.returncode != 0:
        raise CliError("vision_dependency_missing",
                       "隔离 Python 无法加载实时视觉 worker 或 OpenCV。请在该环境安装支持实时视觉的 "
                       "unity-run-bridge CLI 和 OpenCV 依赖，再重试；未启动 Bridge 会话")


def cmd_vision(args: argparse.Namespace) -> dict[str, Any]:
    from unityctl.realtime_vision_worker import load_profile

    project = find_unity_project_root(args.project_path or Path.cwd())
    python = args.vision_python.expanduser().absolute()
    profile, template = (file.expanduser().absolute() for file in (args.profile, args.template))
    if not python.is_file() or not os.access(python, os.X_OK):
        raise CliError("vision_python_unavailable", "--vision-python 须指向可执行的隔离 Python")
    if not 1 <= args.timeout <= 60 or not template.is_file():
        raise CliError("invalid_argument", "--timeout 须为 1–60 秒，且 --template 必须是本机文件")
    try:
        load_profile(profile, continuous=True)
    except (OSError, ValueError) as exc:
        raise CliError("invalid_vision_profile", str(exc)) from exc

    info = discover(project)
    client = BridgeClient(info.base_url, info.token)
    requirements = check_requirements(client.get_capabilities(), ["realtime-vision-v1"], REALTIME_VISION_REQUIREMENTS)
    if any(item["state"] != "available" for item in requirements):
        raise CliError("bridge_capability_missing", "实时视觉能力未核验；先运行 unityctl doctor --realtime-vision")
    ready = client.get("vision/v1/status")
    if ready.get("ready") is not True:
        raise CliError(ready.get("reason") or "vision_not_ready", "实时控制未就绪；先运行 unityctl doctor --realtime-vision")
    if ready.get("sessionActive") is not False:
        raise CliError("session_busy", "已有 Bridge 会话；不会覆盖或结束其他会话")
    _preflight_vision_worker(python)
    state = project / ".unity-agent"
    if state.is_symlink() or (state / "sessions").is_symlink():
        raise CliError("invalid_session_path", "实时证据目录不得是符号链接")
    session = create_session(project, "vision", None, "vision", "")
    server, viewer, opened = None, None, False
    reason, terminal, watch_url = None, {}, None
    try:
        client.post("session/start", {"sessionId": session.session_id, "sessionPath": str(session.session_path),
                                      "requireIdleSession": True})
        opened = True
        update_session_status(session.session_path, "running", started_at=format_time(utc_now()))
        if args.watch:
            server, watch_url = create_watch_server(project, session_id=session.session_id, realtime=True)
            viewer = threading.Thread(target=server.serve_forever, daemon=True)
            viewer.start()
            print(json.dumps({"event": "vision_watch", "sessionId": session.session_id, "url": watch_url},
                             ensure_ascii=False), flush=True)
        command = [str(python), "-I", "-m", "unityctl.realtime_vision_worker", "--project", str(project),
                   "--session-id", session.session_id, "--profile", str(profile), "--template", str(template),
                   "--continuous", "--timeout", str(args.timeout)]
        if args.record_evidence:
            command.append("--record-evidence")
        exit_code, outcome = _run_vision_worker(command, session.session_id, args.timeout + 32)
        terminal = outcome.get("control") or {}
        if exit_code != 0:
            reason = outcome.get("code") or outcome.get("reason") or "vision_worker_failed"
        elif terminal.get("state") != "ended" or not terminal.get("deviceRemoved") or not terminal.get("releaseQueued"):
            reason = "vision_control_release_unverified"
    except subprocess.TimeoutExpired:
        reason = "vision_worker_timeout"
    except KeyboardInterrupt:
        reason = "vision_run_interrupted"
    except (OSError, ValueError, BridgeClientError) as exc:
        reason = getattr(exc, "code", None) or "vision_run_failed"
    finally:
        if viewer is not None:
            server.shutdown()
            viewer.join()
        if server is not None:
            server.server_close()
        if opened:
            try:
                client.post("session/end", {"requiredSessionId": session.session_id})
            except BridgeClientError as exc:
                if not reason:
                    reason = exc.code
        if reason:
            mark_session_failed(session.session_path, reason, ended_at=format_time(utc_now()))
        else:
            update_session_status(session.session_path, "stopped", ended_at=format_time(utc_now()))
    return {"ok": reason is None, "code": reason or "ok", "sessionId": session.session_id,
            "sessionPath": str(session.session_path), "queued": terminal.get("queued"),
            "releaseQueued": terminal.get("releaseQueued") is True, "deviceRemoved": terminal.get("deviceRemoved") is True,
            "playerResult": "unverified", "historyCommand": watch_command(project, session.session_id)}


def cmd_test(args: argparse.Namespace) -> dict[str, Any]:
    try:
        if args.test_command == "status":
            return read_test_job(find_unity_project_root(args.project_path or Path.cwd()), args.job_id)
        effective = resolve_effective_config(project_path=args.project_path)
        return run_tests(
            effective.project_path, args.unity or effective.unity_executable_path,
            mode=args.mode, test_filter=args.filter, job_id=args.job_id, timeout=args.timeout,
        )
    except UtfError as exc:
        raise CliError(exc.code, str(exc)) from exc


def cmd_build(args: argparse.Namespace) -> dict[str, Any]:
    effective = resolve_effective_config(project_path=args.project_path)
    timeout_seconds = (
        args.timeout if args.timeout is not None else effective.timeouts.build_seconds
    )

    try:
        result = run_build(
            project_path=effective.project_path,
            unity_executable=effective.unity_executable_path,
            target=args.target,
            output_path=args.output_path,
            timeout_seconds=timeout_seconds,
            clean=args.clean,
        )
    except BuildError as exc:
        raise CliError(exc.code, str(exc)) from exc

    report = result.report
    return {
        "ok": result.ok,
        "code": "ok" if result.ok else "build_failed",
        "buildId": result.build_id,
        "result": result.result,
        "reportPath": str(result.report_path),
        "logPath": str(result.log_path),
        "outputPath": report.get("outputPath") or str(result.output_path),
        "sizeBytes": report.get("sizeBytes"),
        "durationMs": report.get("durationMs"),
        "errors": report.get("errors", []),
        "warnings": report.get("warnings", []),
        "reportSource": report.get("reportSource"),
    }


def cmd_build_size(args: argparse.Namespace) -> dict[str, Any]:
    if not any((args.build_dir, args.log, args.artifact, args.scan_platform)):
        raise CliError("invalid_request", "请指定 --build-dir、--log、--artifact 或 --scan-platform")
    if not 1 <= args.top <= 1000:
        raise CliError("invalid_request", "--top 必须在 1 至 1000 之间")

    def budget_bytes(raw: str | None, option: str) -> int | None:
        if raw is None:
            return None
        try:
            value = Decimal(raw)
        except InvalidOperation as exc:
            raise CliError("invalid_request", f"{option} 必须是有限正数") from exc
        if not value.is_finite() or not Decimal(1) / 2**20 <= value <= 2**40:
            raise CliError("invalid_request", f"{option} 必须是有限正数，且预算至少 1 字节")
        return int(value * 2**20)

    result = analyze_build_size(
        build_dir=args.build_dir.expanduser() if args.build_dir is not None else None,
        log=args.log.expanduser() if args.log is not None else None,
        artifact=args.artifact.expanduser() if args.artifact is not None else None,
        report_budget_bytes=budget_bytes(args.report_budget_mib, "--report-budget-mib"),
        artifact_budget_bytes=budget_bytes(args.artifact_budget_mib, "--artifact-budget-mib"),
        top=args.top,
    )
    if args.scan_platform:
        project = find_unity_project_root(args.project_path or Path.cwd())
        result["assetScan"] = scan_build_assets(project, args.scan_platform, args.max_texture_size)
    return result


def cmd_health(args: argparse.Namespace) -> dict[str, Any]:
    effective = resolve_effective_config(project_path=args.project_path)
    timeout_seconds = args.timeout if args.timeout is not None else effective.timeouts.play_seconds
    checks = [name.strip() for name in args.check.split(",")] if args.check else None

    try:
        result = run_health(
            project_path=effective.project_path,
            effective=effective,
            checks=checks,
            timeout_seconds=timeout_seconds,
        )
    except HealthError as exc:
        raise CliError(exc.code, str(exc)) from exc

    return {
        "ok": result["ok"],
        "code": "ok" if result["ok"] else "health_check_failed",
        "status": result["status"],
        "checks": result["checks"],
    }


# 聚合 code 取"变更程度最高"的 action（索引越小优先级越高）
_SKILL_ACTION_PRIORITY = ["installed", "updated", "already_installed", "up_to_date"]


def cmd_skills(args: argparse.Namespace) -> dict[str, Any]:
    # 绝对路径 --target 不依赖项目根目录，找不到项目也允许安装
    project_path: Path | None = None
    try:
        project_path = find_unity_project_root(args.project_path or Path.cwd())
    except ConfigError:
        pass

    try:
        skills_dir = resolve_skills_dir(project_path, args.target)
        results = install_all_skills(
            skills_dir,
            version=__version__,
            overwrite=args.skills_command == "update",
        )
    except SkillError as exc:
        raise CliError("invalid_request", str(exc)) from exc

    entries: list[dict[str, Any]] = []
    for result in results:
        entry: dict[str, Any] = {
            "name": result.name,
            "action": result.action,
            "skillPath": str(result.skill_path),
        }
        if result.previous_version is not None and result.previous_version != result.version:
            entry["previousVersion"] = result.previous_version
        entries.append(entry)

    payload: dict[str, Any] = {
        "ok": True,
        "code": min((r.action for r in results), key=_SKILL_ACTION_PRIORITY.index),
        "version": __version__,
        "skills": entries,
    }
    if any(r.action == "already_installed" for r in results):
        payload["hint"] = "已存在的 skill 未被覆盖；如需刷新为当前版本内容请运行 unityctl skills update"
    return payload


def _require_capability(client: BridgeClient, capability: str) -> None:
    """新命令（hierarchy/capture/interaction/gameplay/recording/profiling 等）执行前
    调用，缺失能力时给出明确的降级提示，而不是让请求以 404/not_found 失败。"""
    capabilities_response = client.get_capabilities()
    capabilities = capabilities_response.get("capabilities", [])
    if capability not in capabilities:
        raise CliError(
            "bridge_capability_missing",
            f"缺少 {capability} 能力，请检查可选依赖（如 com.unity.ugui）或 Bridge 版本",
        )


def _refresh_client(
    info: BridgeInfo, client: Any, latest_info: BridgeInfo | None
) -> tuple[BridgeInfo, Any]:
    """收敛轮询期间若发生 domain reload，bridge.json 可能被覆盖写出新端口，
    以 poll_until 返回的最新握手信息为准重建 client。"""
    if latest_info is None or latest_info == info:
        return info, client
    return latest_info, BridgeClient(latest_info.base_url, latest_info.token)


def _abort_bridge_session(client: Any) -> None:
    """失败路径下尽力通知 Unity 侧结束 session，让日志文件落盘并停止继续写入；
    通知失败不影响本地的失败记录。"""
    try:
        client.end_session()
    except BridgeClientError:
        pass


def _finalize_failed_session(session_path: Path, project_path: Path, reason: str) -> None:
    mark_session_failed(session_path, reason)
    summary_payload = build_summary(session_path, load_log_rules(project_path))
    write_summary(session_path, summary_payload)


def _resolve_optional_project(args: argparse.Namespace) -> Path:
    try:
        effective = resolve_effective_config(project_path=args.project_path)
        return effective.project_path
    except ConfigError:
        if args.project_path:
            raise
        return Path.cwd()


def _error_code(exc: Exception) -> str:
    if isinstance(exc, CliError):
        return exc.code
    if isinstance(exc, BridgeClientError):
        return exc.code
    if isinstance(exc, DiscoveryError):
        return exc.code
    return "internal_error"


def print_json(payload: dict[str, Any], stream: Any = None) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2), file=stream or sys.stdout)


def confirm_init(project_path: Path, force: bool = False) -> None:
    if not sys.stdin.isatty():
        raise ValueError("init 需要确认项目路径；在脚本中请添加 --yes")
    action = "覆盖已有 config.json / config.local.json" if force else "初始化缺失配置"
    print(f"将为以下 Unity 项目{action}：", file=sys.stderr)
    print(str(project_path), file=sys.stderr)
    answer = input("是否继续？[y/N] ").strip().lower()
    if answer not in {"y", "yes"}:
        raise ValueError("用户取消 init")


def confirm_install_package(project_path: Path, package_ref: str) -> bool:
    print(
        f"检测到 {project_path / 'Packages' / 'manifest.json'} 中缺少 "
        f"{UNITY_AGENT_BRIDGE_PACKAGE_ID} 依赖。",
        file=sys.stderr,
    )
    print(f"将写入引用：{package_ref}", file=sys.stderr)
    answer = input("是否写入 Packages/manifest.json？[y/N] ").strip().lower()
    return answer in {"y", "yes"}


def resolve_session_path(args: argparse.Namespace, project_path: Path) -> Path:
    if getattr(args, "latest", False):
        return find_latest_session_path(project_path)
    if args.session_path:
        return Path(args.session_path).expanduser().resolve()
    raise ValueError("--session-path or --latest is required")


def wait_for_handshake(
    project_path: Path,
    expected_pid: int,
    timeout_seconds: float,
    poll_interval: float = 0.5,
) -> BridgeInfo:
    deadline = time.monotonic() + timeout_seconds
    last_error: Exception | None = None
    while True:
        try:
            info = discover(project_path)
            if info.pid == expected_pid:
                return info
        except DiscoveryError as exc:
            last_error = exc
        if time.monotonic() > deadline:
            detail = f"：{last_error}" if last_error else ""
            raise CliError("timeout", f"等待 Unity Editor 完成握手超时{detail}")
        time.sleep(poll_interval)


if __name__ == "__main__":
    raise SystemExit(main())
