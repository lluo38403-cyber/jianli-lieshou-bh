"""Built-in BossHunter Browser Runtime management."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.parse
from importlib.resources import files
from pathlib import Path
from typing import Any

from bosshunter.config import DEFAULTS
from bosshunter.lazy_module import lazy_module

# v30 启动提速：httpx 只在第一次真正发 HTTP 请求时才导入（冷导入
# 约 0.4 秒，启动首屏用不上）。见 bosshunter.lazy_module 的说明：
# 代理是真实的模块全局名，函数里直接用、测试照常 patch。
httpx = lazy_module("httpx")


_logger = logging.getLogger(__name__)

_browser_config: dict[str, Any] | None = None
_runtime_process: subprocess.Popen | None = None
_MIN_NODE_MAJOR = 22

# v25 孤儿进程清理：我们自己拉起的自动化 Chrome 的记录。
# 模块级 _launched_browser 是本进程内拉起的记录；落盘 state 文件
# （data/launched-browser.json）是给“任务管理器强杀 exe 后下次启动”
# 的清理用的——进程内记录随强杀一起丢了，state 文件还在。
# 只认我们拉起的 Chrome：杀之前必须核对命令行含专用配置目录或
# 调试端口（见 _matches_our_browser_markers），绝不按映像名全局杀。
_launched_browser: dict[str, Any] | None = None
# v61：任务进行中用户关了工作浏览器，绝不能再把它拉起来（“关不掉”
# 就是这么来的：每次 CDP 调用失败都会触发 ensure_runtime 重新拉起）。
# tasks.py 的任务线程在任务开始时把 _task_no_relaunch 置 True，结束
# 时复位；_task_browser_was_up 只在任务进行中浏览器曾经连上过时才
# 为 True——任务第一次拉起浏览器不受影响，去登录等任务外操作也不受
# 影响（那时 flag 是 False）。
_task_no_relaunch: bool = False
_task_browser_was_up: bool = False

# v68：工作浏览器期望的运行模式（进程内覆盖，facade 的开关写这里）。
# None = 没人显式置过，按配置 ui.show_delivery_browser 现算；
# True = 静默无窗口（--headless=new），False = 可见窗口。
_DESIRED_HEADLESS: bool | None = None


def set_desired_headless(value: bool | None) -> None:
    """Set the desired work-browser mode override (v68).

    facade 的“显示浏览器”开关拨动时调：开 → False（可见），
    关 → True（静默无窗口）。None = 撤掉覆盖，回配置现算。
    """
    global _DESIRED_HEADLESS
    _DESIRED_HEADLESS = None if value is None else bool(value)


def get_desired_headless(config: dict[str, Any] | None = None) -> bool:
    """Return whether the work browser should run headless (v68).

    显式覆盖优先；否则看配置 ui.show_delivery_browser（默认关 →
    静默）。配置里没有 ui 段时也默认静默——任务默认后台跑。
    """
    if _DESIRED_HEADLESS is not None:
        return _DESIRED_HEADLESS
    source = config if isinstance(config, dict) else {}
    ui = source.get("ui") if isinstance(source.get("ui"), dict) else {}
    return not bool(ui.get("show_delivery_browser", False))


def set_task_browser_no_relaunch(active: bool) -> None:
    """Set whether a running task may relaunch the work browser.

    True：任务进行中，浏览器没了就别拉了（任务会干净停下）；False：
    恢复默认行为（去登录等任务外操作可以拉起）。复位时把 was_up
    一起清掉，下个任务重新开始记。
    """
    global _task_no_relaunch, _task_browser_was_up
    _task_no_relaunch = bool(active)
    if not _task_no_relaunch:
        _task_browser_was_up = False


def task_browser_gone() -> bool:
    """True when a running task's browser was up and is now unreachable.

    只在任务进行中有效：flag 关着（任务外、CLI）时永远 False，不改
    任何现有行为。runtime_targets 本地调一次 /targets，失败即认为
    浏览器不在了。
    """
    if not _task_no_relaunch or not _task_browser_was_up:
        return False
    try:
        return runtime_targets() is None
    except Exception:
        return False


def ensure_local_no_proxy() -> None:
    """Make sure loopback addresses never go through a proxy in this process.

    用户电脑上的 VPN/代理软件常在环境变量里留 HTTP(S)_PROXY；不少
    库（urllib、requests、websocket-client）默认读环境变量，本机
    回环（面板 127.0.0.1:8686、CDP 代理 127.0.0.1:3456）一旦被送进
    代理就连不上或变慢。httpx 的调用点已经全是 trust_env=False，
    这里是给所有没显式关代理的库兜底：只补 localhost，不动用户原
    来的代理设置（已有值就追加、不覆盖）。
    """
    for name in ("NO_PROXY", "no_proxy"):
        current = os.environ.get(name, "")
        parts = [part.strip() for part in current.split(",") if part.strip()]
        lowered = {part.lower() for part in parts}
        changed = False
        for host in ("127.0.0.1", "localhost"):
            if host not in lowered:
                parts.append(host)
                lowered.add(host)
                changed = True
        if changed:
            os.environ[name] = ",".join(parts)


BROWSER_STATE_FILENAME = "launched-browser.json"
# v68：面板 --app 窗口与工作浏览器拆成两个 Chrome 实例后，面板实例
# 另记一个 state 文件——共用一个文件会互相覆盖，退出清理就可能
# 把面板当成工作浏览器杀掉（或反过来）。
PANEL_STATE_FILENAME = "panel-browser.json"
INSTANCE_FILENAME = ".instance.json"

# data/ 目录显式指定（run_server 起服务时调 set_data_dir 设为
# 服务的 DATA_DIR）。没显式指定时只在 frozen 的 exe 里落盘 state
# 文件；开发环境直接调 launch_debuggable_browser 时不落盘，免得
# 测试/调试把 state 文件写进仓库的 data/。
_DATA_DIR_OVERRIDE: Path | None = None


def set_data_dir(path: str | Path | None) -> None:
    """Set the data dir used for browser/instance state files.

    run_server 在起新服务时调一次；updater/启动清理与本模块共用
    这一处取路径逻辑，不各写各的。
    """
    global _DATA_DIR_OVERRIDE
    _DATA_DIR_OVERRIDE = Path(path) if path is not None else None


def get_data_dir(data_dir: str | Path | None = None) -> Path:
    """Return the data dir for state files (shared by runtime + updater).

    优先级：显式参数 > set_data_dir > BOSSHUNTER_DATA_DIR 环境变量 >
    frozen exe 所在目录下的 data > 含 config.yaml 的仓库根目录下的
    data > 当前工作目录下的 data。
    """
    if data_dir is not None:
        return Path(data_dir)
    if _DATA_DIR_OVERRIDE is not None:
        return _DATA_DIR_OVERRIDE
    env = os.environ.get("BOSSHUNTER_DATA_DIR")
    if env:
        return Path(os.path.expandvars(env))
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "data"
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "config.yaml").is_file():
            return parent / "data"
    return Path.cwd() / "data"


def _state_file_enabled(data_dir: str | Path | None = None) -> bool:
    """Whether state files may be written to disk.

    只有显式指定了 data 目录（参数/set_data_dir/环境变量）或跑在
    frozen 的 exe 里才落盘；其余情况只留内存记录，不往仓库里写文件。
    """
    if data_dir is not None:
        return True
    if _DATA_DIR_OVERRIDE is not None:
        return True
    if os.environ.get("BOSSHUNTER_DATA_DIR"):
        return True
    return bool(getattr(sys, "frozen", False))


def _browser_state_path(
    data_dir: str | Path | None = None, state_filename: str = BROWSER_STATE_FILENAME
) -> Path:
    return get_data_dir(data_dir) / state_filename


def _instance_path(data_dir: str | Path | None = None) -> Path:
    return get_data_dir(data_dir) / INSTANCE_FILENAME

# 自动化浏览器拉起后的起始页：一句中文说明这个窗口是干什么的，
# 别让它空着一张 about:blank 白屏晾在那里（用户会以为出问题了）。
# 不用面板地址：拉浏览器时不一定知道面板端口，data: 页不依赖服务。
_AUTOMATION_START_PAGE = "data:text/html," + urllib.parse.quote(
    "<meta charset=utf-8><title>简历猎手浏览器</title>"
    "<body style=\"font:16px/1.6 sans-serif;color:#555;padding:40px\">"
    "这是简历猎手的浏览器窗口：登录招聘网站、过验证码、投递都在这里进行，"
    "平时不用管它，也不用关。</body>",
    safe="",
)


def _default_browser_config() -> dict[str, Any]:
    defaults = DEFAULTS["browser"]
    result: dict[str, Any] = {}
    for key, value in defaults.items():
        result[key] = value[:] if isinstance(value, list) else value
    return result


def set_browser_config(config: dict[str, Any] | None) -> None:
    """Set process-wide browser config used by facade calls."""
    global _browser_config
    _browser_config = get_browser_config(config)


def get_browser_config(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return browser config merged with defaults."""
    merged = _default_browser_config()
    source = config if config is not None else (_browser_config or {})
    browser = source.get("browser", source) if isinstance(source, dict) else {}
    if isinstance(browser, dict):
        merged.update(browser)
    return merged


def get_runtime_url(config: dict[str, Any] | None = None) -> str:
    """Return configured local runtime URL."""
    browser = get_browser_config(config)
    host = browser.get("proxy_host", "127.0.0.1")
    port = browser.get("proxy_port", 3456)
    return f"http://{host}:{port}"


def get_runtime_script_path() -> Path:
    """Return bundled CDP proxy script path."""
    try:
        script = files(__package__).joinpath("cdp-proxy.mjs")
        path = Path(os.fspath(script))
        if path.exists():
            return path
    except Exception:
        pass
    return Path(__file__).with_name("cdp-proxy.mjs")


def _candidate_node_executables() -> list[str]:
    """Return Node.js candidates without depending only on the caller's PATH."""
    candidates: list[str] = []

    def add(candidate: str | Path | None) -> None:
        if not candidate:
            return
        value = os.fspath(candidate)
        if value not in candidates:
            candidates.append(value)

    # Explicit override stays first for managed and packaged installations.
    add(os.environ.get("BOSSHUNTER_NODE_PATH"))
    add(shutil.which("node"))
    # Keep the command name as a fallback so shell-managed installations and
    # existing tests continue to work even when `which` is unavailable.
    add("node")

    # Some AI desktop runtimes ship a private Node.js but do not export it to
    # child-process PATH. Reuse that executable instead of asking the user to
    # install a duplicate copy.
    executable = Path(sys.executable).resolve()
    for parent in executable.parents:
        add(parent / "node" / "bin" / ("node.exe" if os.name == "nt" else "node"))

    home = Path.home()
    patterns = [
        ".cache/codex-runtimes/*/dependencies/node/bin/node",
        ".nvm/versions/node/*/bin/node",
        ".volta/bin/node",
        ".local/share/fnm/node-versions/*/installation/bin/node",
        ".local/share/mise/installs/node/*/bin/node",
        ".asdf/installs/nodejs/*/bin/node",
    ]
    for pattern in patterns:
        for candidate in sorted(home.glob(pattern), reverse=True):
            add(candidate)

    if os.name == "nt":
        for root_name in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"):
            root = os.environ.get(root_name)
            if root:
                add(Path(root) / "nodejs" / "node.exe")
                add(Path(root) / "Programs" / "nodejs" / "node.exe")
    else:
        add("/opt/homebrew/bin/node")
        add("/usr/local/bin/node")
        add("/opt/local/bin/node")

    return candidates


def _node_major(version: str) -> int | None:
    match = re.match(r"^v?(\d+)", version.strip())
    return int(match.group(1)) if match else None


def check_node_available() -> dict[str, Any]:
    """Find a Node.js runtime new enough for the bundled browser component."""
    errors: list[str] = []
    for executable in _candidate_node_executables():
        if executable != "node" and not Path(executable).is_file():
            continue
        try:
            # creationflags 只在 Windows 上传：CPython 在非 Windows 上
            # 收到非零 creationflags 直接抛 ValueError（之前没加这个
            # 判断，verify 全量跑出 16 个失败，全是这一句）。
            run_kwargs: dict[str, Any] = {}
            if os.name == "nt":
                # Windows 上不加这个，node --version 会闪一下黑框。
                # fallback 写死真实值 0x08000000：Linux 上 subprocess
                # 没有这个属性，传了也会被忽略，测试还能断言到。
                run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            result = subprocess.run(
                [executable, "--version"],
                capture_output=True,
                text=True,
                timeout=5,
                **run_kwargs,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            errors.append(str(exc))
            continue

        version = (result.stdout or result.stderr or "").strip()
        major = _node_major(version)
        if result.returncode == 0 and major is not None and major >= _MIN_NODE_MAJOR:
            return {
                "available": True,
                "version": version or None,
                "executable": executable,
                "error": None,
            }
        if version:
            errors.append(f"{executable}: {version}（需要 Node.js {_MIN_NODE_MAJOR}+）")

    return {
        "available": False,
        "version": None,
        "executable": None,
        "error": errors[-1] if errors else f"未找到 Node.js {_MIN_NODE_MAJOR}+",
    }


def _fetch_runtime_health(url: str, timeout: float) -> dict[str, Any] | None:
    """GET one runtime /health URL; None when it does not answer healthy JSON."""
    try:
        response = httpx.get(url, timeout=timeout, trust_env=False)
        if response.status_code == 200:
            data = response.json()
            return data if isinstance(data, dict) else None
    except (httpx.HTTPError, ValueError):
        return None
    return None


def runtime_health(config: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Return `/health` JSON when the runtime responds.

    读时兜底，不写盘：配置端口（新加载的 config.yaml，默认 3456）连不上
    或返回的不是 bosshunter 时，再试进程内 _browser_config 的代理端口——
    端口回退（_switch_runtime_port）只改了内存，没写 config.yaml，走新
    加载配置的调用会去连旧端口。试通了就采用：set_browser_config 更新
    进程内配置，并把本次传入的 config dict 也同步成新端口（与
    _switch_runtime_port 同款内存同步，不写盘），这样同一次调用链里的
    runtime_targets 也能连上新端口。兜底探测用 1 秒短超时，别让失败
    路径变慢太多。兜底没通时返回主端口的原结果（可能是非 bosshunter
    的 health dict，调用方靠它报“端口被占用”；连不上时返回 None）。
    """
    primary = _fetch_runtime_health(f"{get_runtime_url(config)}/health", timeout=3)
    if primary and primary.get("runtime") == "bosshunter":
        return primary
    if _browser_config is None:
        return primary
    fallback_browser = get_browser_config(_browser_config)
    primary_browser = get_browser_config(config)
    try:
        fallback_port = int(fallback_browser.get("proxy_port", 3456))
    except (TypeError, ValueError):
        return primary
    try:
        primary_port = int(primary_browser.get("proxy_port", 3456))
    except (TypeError, ValueError):
        primary_port = 3456
    if fallback_port == primary_port:
        return primary
    fallback_host = str(fallback_browser.get("proxy_host", "127.0.0.1"))
    fallback = _fetch_runtime_health(f"http://{fallback_host}:{fallback_port}/health", timeout=1)
    if fallback and fallback.get("runtime") == "bosshunter":
        _logger.warning(
            "配置端口 %s 连不上，改用进程内已切换的端口 %s",
            primary_port,
            fallback_port,
        )
        set_browser_config(dict(fallback_browser))
        if isinstance(config, dict):
            if isinstance(config.get("browser"), dict):
                config["browser"]["proxy_port"] = fallback_port
            else:
                config["proxy_port"] = fallback_port
        return fallback
    return primary


def is_bosshunter_runtime(config: dict[str, Any] | None = None) -> bool:
    """Return True only when the local service identifies as BossHunter Runtime."""
    health = runtime_health(config)
    return bool(health and health.get("runtime") == "bosshunter")


def runtime_targets(config: dict[str, Any] | None = None) -> list[dict[str, Any]] | None:
    """Return runtime page targets when Chrome and BossHunter Runtime are ready."""
    if not is_bosshunter_runtime(config):
        return None
    try:
        response = httpx.get(f"{get_runtime_url(config)}/targets", timeout=5, trust_env=False)
        if response.status_code == 200:
            data = response.json()
            if isinstance(data, list):
                return data
    except (httpx.HTTPError, ValueError):
        return None
    return None


def _is_port_available(host: str, port: int) -> bool:
    # No SO_REUSEADDR here: on Windows it allows binding ports already in use,
    # which would make this probe report occupied ports as available.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def _is_port_bindable_with_reuse(host: str, port: int) -> bool:
    """True when binding with SO_REUSEADDR succeeds (v69 run4).

    只用来区分“真有人在监听”和“刚死掉的 Chrome 留下的 TIME_WAIT”：
    Linux 上 SO_REUSEADDR 绑不上正在监听的端口（EADDRINUSE），只
    能绑 TIME_WAIT / 空闲端口；Chrome 自己的调试端口也是这么绑的，
    所以 TIME_WAIT 端口新 Chrome 照样能用。Windows 上 SO_REUSEADDR
    会抢正在监听的端口，绝不能用——调用方只在非 Windows 下调它。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def _find_available_runtime_port(browser: dict[str, Any]) -> int | None:
    host = browser.get("proxy_host", "127.0.0.1")
    start_port = int(browser.get("proxy_port", 3456))
    for port in range(start_port + 1, min(start_port + 100, 65535) + 1):
        if _is_port_available(host, port):
            return port
    return None


def _switch_runtime_port(config: dict[str, Any] | None, browser: dict[str, Any], port: int) -> None:
    global _browser_config
    browser["proxy_port"] = port
    if isinstance(config, dict):
        if isinstance(config.get("browser"), dict):
            config["browser"]["proxy_port"] = port
        else:
            config["proxy_port"] = port
    _browser_config = browser


def _runtime_env(config: dict[str, Any] | None = None) -> dict[str, str]:
    browser = get_browser_config(config)
    env = os.environ.copy()
    env["BOSSHUNTER_BROWSER_PROXY_PORT"] = str(browser.get("proxy_port", 3456))
    env["BOSSHUNTER_CHROME_PORTS"] = ",".join(str(port) for port in browser.get("chrome_ports", [9222, 9229, 9333]))
    env["BOSSHUNTER_ENABLE_PORT_GUARD"] = "true" if browser.get("enable_port_guard", True) else "false"
    return env


def get_browser_profile_dir() -> Path:
    """Return the dedicated profile dir for the browser we launch ourselves.

    专用配置目录（不是用户日常 Chrome 的默认配置）：用户日常 Chrome
    可能已经在运行，单实例机制下再拉一个 chrome.exe 只会在已有实例里
    开窗口，--remote-debugging-port 不生效；专用目录保证每次都能拉起
    一个真正带调试端口的实例。登录态就存在这个目录里，重启仍在。
    """
    override = os.environ.get("BOSSHUNTER_BROWSER_PROFILE_DIR")
    if override:
        return Path(os.path.expandvars(override))
    return Path.home() / ".jianli-lieshou" / "browser-profile"


def get_panel_profile_dir() -> Path:
    """Return the dedicated profile dir for the panel --app window (v68).

    v68 起面板与工作浏览器是两个 Chrome 实例，不能再共用一个配置
    目录（Chrome 会锁目录，第二个实例根本起不来——起来的那个会
    直接把窗口交接给已在跑的实例，--headless 参数也被吞掉）。
    面板用自己的目录；工作浏览器继续用 browser-profile，登录态
    零迁移。面板在这个目录里只存三项小状态（新手引导完成、跳过
    更新版本、面准备地址），换目录只会让它们重置一次。
    """
    override = os.environ.get("BOSSHUNTER_PANEL_PROFILE_DIR")
    if override:
        return Path(os.path.expandvars(override))
    return Path.home() / ".jianli-lieshou" / "panel-profile"


def pick_panel_debug_port(config: dict[str, Any] | None = None) -> int | None:
    """Return the debug port for the panel --app instance (v68).

    与工作浏览器的 chrome_ports 完全分开（默认 [9233, 9243, 9253]），
    这样 cdp-proxy（只扫 chrome_ports）永远连不到面板实例，只连
    工作浏览器。已在监听的端口优先复用，否则第一个空闲端口。
    """
    browser = get_browser_config(config)
    ports = [int(port) for port in browser.get("panel_ports", [9233, 9243, 9253])]
    for port in ports:
        if _chrome_debug_version(port) is not None:
            return port
    for port in ports:
        if _is_port_available("127.0.0.1", port):
            return port
    return None


def pick_chrome_debug_port(config: dict[str, Any] | None = None) -> int | None:
    """Return the debug port our browser instance should use (v27).

    An already-listening configured port wins (reuse the running instance,
    ours or the user's); otherwise the first free configured port; None
    when every configured port is busy without answering. The app window
    and the work browser share this pick, so both land in one Chrome
    instance instead of two taskbar icons.
    """
    browser = get_browser_config(config)
    ports = [int(port) for port in browser.get("chrome_ports", [9222, 9229, 9333])]
    for port in ports:
        if _chrome_debug_version(port) is not None:
            return port
    for port in ports:
        if _is_port_available("127.0.0.1", port):
            return port
    return None


def _chrome_debug_version(port: int) -> dict[str, Any] | None:
    """Return /json/version when a debuggable Chrome answers on this port."""
    try:
        response = httpx.get(f"http://127.0.0.1:{port}/json/version", timeout=2, trust_env=False)
        if response.status_code == 200:
            data = response.json()
            if isinstance(data, dict) and data.get("webSocketDebuggerUrl"):
                return data
    except (httpx.HTTPError, ValueError):
        return None
    return None


# v33：我们拉起的工作浏览器实例的界面语言（与 app_window 那边的
# _CHROME_UI_LANG_ARGS 同一个值、同一原因：--app 窗口与工作浏览器
# 共用一个 Chrome 实例，先拉起实例的那次启动决定语言；v34 起 X 的
# beforeunload 通用确认框已经去掉，--lang=zh-CN 留着只为让这个专用
# 实例的 Chrome 界面保持中文）。
# 只影响我们自己的专用配置目录实例，不动用户日常用的 Chrome。
_CHROME_UI_LANG_ARGS = ["--lang=zh-CN"]

# v61：工作浏览器与面板 --app 窗口都不许走系统代理/VPN——用户电脑
# 上的 VPN（代理模式）会把系统代理指向自己，Chrome 默认继承系统
# 代理，BOSS 的流量就被截走（变慢、断连、证书被换）；--no-proxy-server
# 让 Chrome 直连，不认任何系统代理。TUN 模式的 VPN 在网卡层截流，
# 浏览器参数拦不住它，但代理模式是最常见的干扰来源，先把这条路断掉。
_CHROME_NO_PROXY_ARGS = ["--no-proxy-server"]

# v68：静默模式的启动参数。--headless=new 是新版无头模式：没有窗口、
# 不进任务栏、不抢焦点，但同一个 --user-data-dir 下的登录态（cookie、
# 本地存储）和 CDP 调试端口都照常工作——静默任务照样能继承“去登录”
# 保存的账号。模式是启动时定的，改模式必须重拉浏览器（见
# launch_debuggable_browser），运行中改不了。
_HEADLESS_ARGS = ["--headless=new"]


def _launch_kwargs() -> dict[str, Any]:
    """Detached-process kwargs shared by the proxy and the browser launch.

    Windows 上再加 CREATE_NO_WINDOW：detached 的进程自己没有控制台，
    但它拉起的控制台子程序会各自新开黑框；CREATE_NO_WINDOW 让整条
    链都不开窗口（node --version 探测、cdp-proxy、Chrome 拉起都走这里）。
    """
    kwargs: dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "nt":
        # getattr fallback 写死真实值：Linux 上 subprocess 没有这些
        # 属性，测试里把 os.name 扮成 nt 时也不会炸。
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
    else:
        kwargs["start_new_session"] = True
    return kwargs


def _our_launched_record() -> dict[str, Any] | None:
    """Return our recorded work-browser launch (memory first, else state file)."""
    if _launched_browser is not None:
        return _launched_browser
    return _read_browser_state()


def _record_alive(record: dict[str, Any] | None) -> bool:
    """True when the recorded Chrome is still our process (pid + cmdline).

    本进程拉起的（有 Popen 句柄）：poll() 一下就够了，不用再跑
    PowerShell 查命令行——热路径（每 5 秒守望、每次显隐决策）都
    走这里，贵不得。只有 state 文件里的记录（别的进程拉的、或本
    进程重启后）才按 PID 查命令行核对标记。
    """
    if not isinstance(record, dict):
        return False
    proc = record.get("proc")
    if proc is not None:
        try:
            return proc.poll() is None
        except Exception:
            pass
    pid = record.get("pid")
    if not isinstance(pid, int) or pid <= 0 or not _pid_alive(pid):
        return False
    info = _process_info(pid)
    if info is None:
        return False
    return _matches_our_browser_markers(
        info.get("cmdline") or "", record.get("profile_dir"), record.get("port")
    )


def launch_debuggable_browser(
    config: dict[str, Any] | None = None,
    target_url: str | None = None,
    headless: bool | None = None,
) -> bool:
    """Launch the selected browser with a debug port when nothing debuggable is up.

    先看配置的 chrome_ports 有没有已经在监听的调试端口（用户自己拉的
    也认）；没有才按 browser.browser_choice 解析到的启动文件拉一个：
    专用配置目录 + --remote-debugging-port。手动路径优先于自动检测；
    所选浏览器找不到时按 Chrome→Edge 回落（见 resolve_browser_executable），
    仍找不到返回 False，调用方给面板中文提示，不要静默失败。
    拉起后等调试端口应答才算成功。用户关了自动拉起
    （browser.auto_launch_browser=false）或运行组件本身就不自启时不动。

    target_url：拉起后直接打开的目标页（去登录的登录页、任务页地址）；
    不给时才用一句中文说明的 data: 起始页兜底，不再先停在任何起始页。
    注意：不加 --disable-blink-features=AutomationControlled——CDP 直连
    的真人 Chrome 里 navigator.webdriver 本来就是 false（见 antibot.py），
    这参数除了让 Chrome 顶上挂一条“您使用的是不受支持的命令行标记”
    警告，什么都没多做。起始页也不用 about:blank，改成一句中文说明，
    免得空闲时一张白屏晾在那里。

    v68 headless：headless=True 时加 --headless=new 拉无窗口实例
    （同一 --user-data-dir，登录态照常保留）；False 时拉可见窗口。
    headless=None 时按 get_desired_headless(config) 现算（开关关 →
    静默）。模式是启动时定的：我们自己拉的实例在跑、模式不对就
    先停掉再按新模式重拉（同一配置目录，登录态不丢）；外来实例
    占着端口时，要可见就复用它（旧行为），要静默就换下一个空闲
    端口拉自己的（绝不在别人的可见浏览器里静默跑任务）。
    """
    browser = get_browser_config(config)
    if browser.get("runtime") != "builtin" or not browser.get("auto_start_proxy", True):
        return False
    if not browser.get("auto_launch_browser", True):
        return False
    want_headless = headless if headless is not None else get_desired_headless(config)
    ports = [int(port) for port in browser.get("chrome_ports", [9222, 9229, 9333])]
    # v68：我们自己拉的实例还在——模式对就复用，不对就停掉重拉。
    ours = _our_launched_record()
    if ours is not None and _record_alive(ours):
        try:
            our_port = int(ours.get("port"))
        except (TypeError, ValueError):
            our_port = None
        if our_port is not None:
            if _chrome_debug_version(our_port) is None:
                # 还在启动中：等它应答，别另起一个抢同一个配置目录。
                deadline = time.time() + 15.0
                while _chrome_debug_version(our_port) is None and time.time() < deadline:
                    time.sleep(0.5)
            if _chrome_debug_version(our_port) is not None:
                if bool(ours.get("headless", False)) == want_headless:
                    return True
                stop_launched_browser(which="work")
            else:
                # 一直不应答：当成僵死的实例停掉，再拉新的。
                stop_launched_browser(which="work")
    # 选端口：已在监听的外来实例，要可见就复用、要静默就跳过；
    # 没人监听的第一个空闲端口才是我们拉新实例的位置。
    # v69：刚停掉旧实例时调试端口可能还被没死透的子进程占着（应答
    # 不到、也绑不上），立刻判无端口会让一次切换白白失败；最多等
    # 10 秒让端口释放出来再选——v68 的停旧要烧 10 秒才把这个问题
    # 盖住，v69 停旧快了才暴露出来（T2b 实测：三个端口全被占着，
    # launch 直接 False）。
    # v69 run4 再修两处：① 应答的实例未必可见——刚停掉的无头实例还
    # 在应答时不能当成可见实例复用（不拉新实例、也不写记录，调用方
    # 以为切好了其实没浏览器）；只复用 UA 里没有 HeadlessChrome 的
    # 真可见实例，无头应答当成还在释放、等它死透。② 没人应答但普
    # 通 bind 失败的端口可能是 TIME_WAIT（刚死掉的 Chrome 的连接
    # 还在内核里挂约 30 秒，没进程占着）：Linux 下 SO_REUSEADDR 能
    # 绑上就说明是 TIME_WAIT，新 Chrome 照样能用，直接选它，别等
    # 满 10 秒再失败；Windows 下 SO_REUSEADDR 会抢监听端口，不用。
    port: int | None = None
    scan_deadline = time.time() + 10.0
    while port is None:
        for candidate in ports:
            version = _chrome_debug_version(candidate)
            if version is not None:
                if not want_headless and "headlesschrome" not in str(
                    version.get("User-Agent", "")
                ).lower():
                    return True
                continue
            if _is_port_available("127.0.0.1", candidate) or (
                not _is_windows()
                and _is_port_bindable_with_reuse("127.0.0.1", candidate)
            ):
                port = candidate
                break
        if port is None:
            if time.time() >= scan_deadline:
                break
            time.sleep(0.5)
    if port is None:
        return False
    # diagnostics.py 在模块层 import 本模块，模块层反向 import 会循环；
    # 调用时两边都已加载完成，函数内 import 安全。
    from bosshunter.browser.diagnostics import resolve_browser_executable

    resolved = resolve_browser_executable(config)
    executable = resolved.get("executable")
    if not executable:
        return False
    profile_dir = get_browser_profile_dir()
    try:
        profile_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    start_page = target_url if isinstance(target_url, str) and target_url.startswith(("http://", "https://")) else _AUTOMATION_START_PAGE
    args = [
        executable,
        *_CHROME_UI_LANG_ARGS,
        *_CHROME_NO_PROXY_ARGS,
    ]
    if want_headless:
        args.extend(_HEADLESS_ARGS)
    args.extend(
        [
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            start_page,
        ]
    )
    try:
        proc = subprocess.Popen(
            args,
            **_launch_kwargs(),
        )
    except OSError:
        return False
    # 记下我们拉起的这个 Chrome（PID + 配置目录 + 调试端口 + 模式）：
    # 正常退出时 shutdown_browser_resources 按这条记录停它；进程被强杀
    # 后下次启动按落盘的 state 文件清它。端口已在监听时提前 return
    # True 的那个 Chrome 不是我们拉的，不记、不碰。
    _record_launched_browser(proc, profile_dir, port, executable, headless=want_headless)
    deadline = time.time() + 15.0
    while True:
        if _chrome_debug_version(port) is not None:
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.5)


def _is_windows() -> bool:
    """是不是 Windows。单独成函数是为了测试能扮成 Windows 走一遍：
    直接 patch os.name 会连 pathlib.Path 一起改成 WindowsPath，
    在 Linux 上根本建不出来（与 updater.py 的同名 helper 同理）。"""
    return os.name == "nt"


def start_runtime(config: dict[str, Any] | None = None, node_executable: str = "node") -> subprocess.Popen:
    """Start the bundled Node.js browser runtime."""
    global _runtime_process
    script_path = get_runtime_script_path()
    kwargs: dict[str, Any] = {
        "env": _runtime_env(config),
        **_launch_kwargs(),
    }
    _runtime_process = subprocess.Popen([node_executable, str(script_path)], **kwargs)
    return _runtime_process


def stop_runtime(timeout: float = 10.0) -> bool:
    """Stop the Browser Runtime started by start_runtime().

    只停我们自己拉起的那个 node 子进程（_runtime_process）及其后代：
    用户自己的浏览器绝不是它的子进程——launch_debuggable_browser
    是另外拉起的、用户自己拉的更不是；cdp-proxy.mjs 自己也不拉
    浏览器（只连 CDP），所以按进程树杀不会碰到用户浏览器。
    杀树的原因：更新换文件时，_internal 里被孤儿 node 占住的文件
    （如 patchright driver 的 node.exe）会让 robocopy 换不上去；
    更新前先停掉 runtime，bat 的等待/强制结束循环是后备。

    幂等：没拉起过、已经退了、重复调用都返回 True。失败只记日志、
    不抛异常——apply_update 起 bat 之前调它，停不掉也不能挡更新。
    """
    global _runtime_process
    proc = _runtime_process
    _runtime_process = None
    if proc is None:
        return True
    try:
        if proc.poll() is not None:
            return True
    except Exception as exc:
        _logger.warning("stop_runtime: 检查 runtime 进程状态失败：%s", exc)
        return False
    try:
        if _is_windows():
            # Windows 上按进程树杀：runtime node 下面可能还有子进程；
            # 只认我们拉起的这个 PID 的树，不碰别的 node/浏览器。
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    capture_output=True,
                    timeout=15,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                )
            except Exception as exc:
                _logger.warning("stop_runtime: taskkill 失败：%s", exc)
        else:
            # POSIX：start_runtime 用 start_new_session 拉起，先温柔停。
            try:
                proc.terminate()
            except Exception as exc:
                _logger.warning("stop_runtime: terminate 失败：%s", exc)
        try:
            proc.wait(timeout=max(0.0, float(timeout)))
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except Exception as exc:
                _logger.warning("stop_runtime: kill 失败：%s", exc)
            try:
                proc.wait(timeout=5)
            except Exception as exc:
                _logger.warning("stop_runtime: 等 runtime 进程退出失败：%s", exc)
                return False
        return proc.poll() is not None
    except Exception as exc:
        _logger.warning("stop_runtime: 停 runtime 进程失败：%s", exc)
        return False


def get_work_browser_status() -> dict[str, Any]:
    """Return the live state of our work-browser instance (v68).

    {"running": bool, "headless": bool | None, "port": int | None} ——
    running 只认我们自己拉的实例（记录 + 进程活着 + 调试端口应答）；
    外来实例不算我们的，headless/port 为 None。
    """
    record = _our_launched_record()
    if record is None or not _record_alive(record):
        return {"running": False, "headless": None, "port": None}
    try:
        port = int(record.get("port"))
    except (TypeError, ValueError):
        return {"running": False, "headless": None, "port": None}
    return {"running": True, "headless": bool(record.get("headless", False)), "port": port}


def _proxy_on_our_browser_in_right_mode(browser: dict[str, Any], want_headless: bool) -> bool:
    """True when the proxy is already on our work browser in the desired mode.

    want_headless 是本次调用要的模式（显式传入的 headless 优先于
    全局开关覆盖）：去登录强制可见时，静默的实例就算“模式不对”，
    不能直接复用、必须重拉。
    """
    try:
        health = runtime_health(browser)
    except Exception:
        return False
    if not isinstance(health, dict):
        return False
    ours = _our_launched_record()
    if ours is None or not _record_alive(ours):
        return False
    try:
        if int(health.get("chromePort")) != int(ours.get("port")):
            return False
    except (TypeError, ValueError):
        return False
    return bool(ours.get("headless", False)) == bool(want_headless)


def _proxy_on_foreign_browser(browser: dict[str, Any]) -> bool:
    """True only when the proxy provably talks to a foreign Chrome (v68).

    健康信息问不到 / 没给 chromePort / 我们没拉过实例时返回 False：
    分不清就别折腾一个已经通着的代理——_proxy_on_our_browser_in_right_mode
    在这几种情况也返回 False，但那是“没法证明是我们”，不是“证明是
    别人的”，不能拿它当重起代理的理由（否则每次健康抖动都多一次重起，
    检测模式还会被逼着拉起 runtime）。
    """
    try:
        health = runtime_health(browser)
    except Exception:
        return False
    if not isinstance(health, dict):
        return False
    actual = health.get("chromePort")
    if actual is None:
        return False
    ours = _our_launched_record()
    if ours is None or not _record_alive(ours):
        return True
    try:
        return int(actual) != int(ours.get("port"))
    except (TypeError, ValueError):
        return False


def _proxy_on_our_browser(browser: dict[str, Any]) -> bool:
    """True when the proxy provably talks to our own work browser (v69).

    不看模式，只认端口：健康信息里的 chromePort 等于我们拉起的实例
    的端口、且记录还活着。健康信息问不到 / 没给 chromePort / 我们
    没拉过实例时返回 False——分不清就别动手（调用方走旧行为）。
    """
    try:
        health = runtime_health(browser)
    except Exception:
        return False
    if not isinstance(health, dict):
        return False
    actual = health.get("chromePort")
    if actual is None:
        return False
    ours = _our_launched_record()
    if ours is None or not _record_alive(ours):
        return False
    try:
        return int(actual) == int(ours.get("port"))
    except (TypeError, ValueError):
        return False


def _proxy_in_wanted_mode(browser: dict[str, Any], want_headless: bool) -> bool:
    """True when the proxy is provably on a browser in the wanted mode (v69).

    静默：代理必须连着我们自己的无头实例（连着外来可见浏览器不算
    静默，宁可报失败）。可见：代理不能连着无头实例——我们新拉的
    可见实例、或以前一样复用的外来可见实例都算；健康信息问不到时
    不拦（一次检查抖动不该拖死一次切换），和 _verify_proxy_on_our_browser
    同款宽容。无头与否认健康信息里的 browserProduct（无头 Chrome
    报 HeadlessChrome/...），不是只看记录。
    """
    if want_headless:
        return _proxy_on_our_browser_in_right_mode(browser, True)
    try:
        health = runtime_health(browser)
    except Exception:
        return True
    if not isinstance(health, dict):
        return True
    product = str(health.get("browserProduct") or "")
    if product and "headless" in product.lower():
        return False
    if _proxy_on_our_browser(browser):
        return _proxy_on_our_browser_in_right_mode(browser, False)
    return True


def _proxy_in_proven_wrong_mode(browser: dict[str, Any], want_headless: bool) -> bool:
    """True only when the proxy provably talks to a browser in the wrong mode (v69).

    只认实证，不认推测：健康信息问不到 / 没给 browserProduct 时返回
    False。可见要 headed：连着的 Chrome 报 HeadlessChrome/... 就是错
    模式；静默要 headless：连着的 Chrome 报不含 Headless 的 product、
    且知道它连在哪个端口（chromePort 在）时就是错模式。给 ensure_runtime
    的重试兜底用——重试不许拉起，修不好模式，不能把“目标在”当成成功。
    """
    try:
        health = runtime_health(browser)
    except Exception:
        return False
    if not isinstance(health, dict):
        return False
    product = str(health.get("browserProduct") or "")
    if not product:
        return False
    if want_headless:
        return health.get("chromePort") is not None and "headless" not in product.lower()
    return "headless" in product.lower()


def _reconnect_runtime_to_our_port(browser: dict[str, Any]) -> None:
    """Restart the proxy with our work-browser port first in its scan (v68).

    只在静默模式下代理连上了外来实例时用：代理按 BOSSHUNTER_CHROME_PORTS
    的顺序扫端口，外来实例占了前面的端口就一直连错。把我们的端口排到
    最前面再重起代理，下次连接就落在我们自己的实例上。代理不是本进程
    拉的（别的 exe 实例在用）时 stop/start 是空操作，改不了顺序——
    那种情况调用方靠事后核对端口发现并报失败，不静默跑错地方。
    """
    ours = _our_launched_record()
    target_port: int | None = None
    if ours is not None and _record_alive(ours):
        try:
            target_port = int(ours.get("port"))
        except (TypeError, ValueError):
            target_port = None
    if target_port is None:
        ports = [int(port) for port in browser.get("chrome_ports", [9222, 9229, 9333])]
        for candidate in ports:
            if _is_port_available("127.0.0.1", candidate):
                target_port = candidate
                break
    if target_port is None:
        return
    ports = [int(port) for port in browser.get("chrome_ports", [9222, 9229, 9333])]
    browser["chrome_ports"] = [target_port] + [port for port in ports if port != target_port]
    try:
        stop_runtime()
    except Exception:
        pass
    node = check_node_available()
    if node.get("available"):
        try:
            start_runtime(browser, str(node.get("executable") or "node"))
        except Exception as exc:
            _logger.warning("_reconnect_runtime_to_our_port: 重起 runtime 失败：%s", exc)


def _verify_proxy_on_our_browser(browser: dict[str, Any], want_headless: bool) -> bool:
    """After (re)launch, confirm the proxy really talks to our instance (v68).

    静默模式才较真：代理连着外来实例时任务会在别人的可见浏览器里跑，
    等于静默失效——宁可报失败也不静默跑错。可见模式沿用旧行为（复用
    外来实例也行），不拦。问不到健康信息时也不拦，免得一次检查抖动
    拖死任务。
    """
    if not want_headless:
        return True
    try:
        health = runtime_health(browser)
    except Exception:
        return True
    if not isinstance(health, dict):
        return True
    actual = health.get("chromePort")
    ours = _our_launched_record()
    if ours is None or actual is None:
        return True
    try:
        if int(actual) != int(ours.get("port")):
            _logger.warning(
                "代理连的 Chrome 端口是 %s，我们的实例在 %s：静默任务不启动",
                actual,
                ours.get("port"),
            )
            return False
    except (TypeError, ValueError):
        return True
    return True


def _wait_for_targets(browser: dict[str, Any], wait_seconds: float) -> bool:
    """Poll the runtime until Chrome targets appear (at least one probe)."""
    deadline = time.time() + wait_seconds
    while True:
        if runtime_targets(browser) is not None:
            set_browser_config(browser)
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.5)


# ─── v25：孤儿进程清理 ─────────────────────────────────────────
# 根因：正常退出路径没人停运行组件 node 树和我们拉起的自动化 Chrome，
# os._exit 又让子进程一律变孤儿。统一清理入口 shutdown_browser_resources
# 由正常退出（atexit/信号/关 --app 窗口）与更新重启前显式调用；
# 任务管理器强杀 exe 时进程内清理跑不了，靠下次启动的
# cleanup_stale_browser_resources 兜底。
# 所有“杀”操作只认我们自己的标记，绝不按映像名全局杀 chrome.exe /
# node.exe，绝不碰用户自己的浏览器。


def _process_info(pid: int) -> dict[str, Any] | None:
    """Return {"executable", "cmdline"} for a pid, or None when it is gone.

    Windows 用 PowerShell 查 Win32_Process；POSIX 读 /proc。查不到
    （进程已死、权限不足）返回 None，调用方按“已不在”处理，绝不
    凭一个裸 PID 就动手。
    """
    if not isinstance(pid, int) or pid <= 0:
        return None
    if _is_windows():
        script = (
            "$p = Get-CimInstance Win32_Process -Filter "
            f'"ProcessId={pid}"; '
            "if ($p) { $p | Select-Object ExecutablePath,CommandLine "
            "| ConvertTo-Json -Compress }"
        )
        try:
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            )
        except Exception:
            return None
        text = (result.stdout or "").strip()
        if not text:
            return None
        try:
            data = json.loads(text)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        return {
            "executable": data.get("ExecutablePath") or "",
            "cmdline": data.get("CommandLine") or "",
        }
    try:
        exe = os.readlink(f"/proc/{pid}/exe")
    except OSError:
        exe = ""
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    return {"executable": exe, "cmdline": raw.replace(b"\x00", b" ").decode("utf-8", "replace").strip()}


def _pid_alive(pid: int) -> bool:
    """Return True when the pid still exists."""
    if _is_windows():
        return _process_info(pid) is not None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _matches_our_browser_markers(cmdline: str, profile_dir: Any, port: Any) -> bool:
    """True only when the cmdline carries our dedicated profile or debug port."""
    text = cmdline or ""
    if profile_dir:
        try:
            if str(profile_dir) and str(profile_dir) in text:
                return True
        except Exception:
            pass
    if port is not None:
        try:
            if f"remote-debugging-port={int(port)}" in text:
                return True
        except (TypeError, ValueError):
            pass
    return False


def _kill_process_tree(pid: int, timeout: float = 10.0, proc: Any | None = None) -> bool:
    """Kill a pid and its descendants; True when it is gone afterwards.

    Windows：taskkill /PID /T /F（只认这一个 PID 的树）；POSIX：先
    SIGTERM 整进程组（拉起时 start_new_session），等几秒、超时再
    SIGKILL。失败只记日志、不抛异常。

    v69：proc（Popen 句柄）传进来时用 proc.poll() 判断死活——子进程
    死后没人 reap 会留僵尸，os.kill(pid, 0) 仍报“活着”，旧代码会把
    两段等待都烧满（各 10 秒）再误报失败；poll() 会收掉僵尸，死活
    判断才准。没传 proc 时行为与以前一致。
    """

    def _alive() -> bool:
        if proc is not None:
            try:
                return proc.poll() is None
            except Exception:
                pass
        return _pid_alive(pid)

    if not _alive():
        return True
    try:
        if _is_windows():
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True,
                    timeout=15,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                )
            except Exception as exc:
                _logger.warning("_kill_process_tree: taskkill 失败（pid=%s）：%s", pid, exc)
        else:
            try:
                os.killpg(pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError as exc:
                    _logger.warning("_kill_process_tree: terminate 失败（pid=%s）：%s", pid, exc)
            deadline = time.time() + max(0.0, float(timeout))
            while _alive() and time.time() < deadline:
                time.sleep(0.2)
            if _alive():
                try:
                    os.killpg(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError as exc:
                        _logger.warning("_kill_process_tree: kill 失败（pid=%s）：%s", pid, exc)
    except Exception as exc:
        _logger.warning("_kill_process_tree: 停进程失败（pid=%s）：%s", pid, exc)
        return False
    deadline = time.time() + max(0.0, float(timeout))
    while _alive() and time.time() < deadline:
        time.sleep(0.2)
    if proc is not None:
        # 刚杀掉的子进程可能是僵尸：wait() 收掉它，poll() 才报已死。
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
    return not _alive()


def _record_launched_browser(
    proc: subprocess.Popen,
    profile_dir: Path,
    port: int,
    executable: str,
    headless: bool = False,
    state_filename: str = BROWSER_STATE_FILENAME,
) -> None:
    """Remember a Chrome we launched ourselves (memory + state file).

    v68：headless 记进记录——模式切换靠它判断当前实例是不是要的
    模式；state_filename 区分工作浏览器（launched-browser.json）与
    面板（panel-browser.json），两个实例各记各的、互不覆盖。面板
    实例只记 state 文件，不进 _launched_browser 内存（那是工作
    浏览器的记录，stop_launched_browser 默认只停工作浏览器）。
    """
    global _launched_browser
    record = {
        "pid": proc.pid,
        "executable": executable,
        "profile_dir": str(profile_dir),
        "port": int(port),
        "proc": proc,
        "headless": bool(headless),
    }
    if state_filename == BROWSER_STATE_FILENAME:
        _launched_browser = record
    if not _state_file_enabled():
        return
    try:
        path = _browser_state_path(state_filename=state_filename)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {key: value for key, value in record.items() if key != "proc"}
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        _logger.warning("_record_launched_browser: 写 state 文件失败：%s", exc)


def _read_browser_state(
    data_dir: str | Path | None = None, state_filename: str = BROWSER_STATE_FILENAME
) -> dict[str, Any] | None:
    try:
        path = _browser_state_path(data_dir, state_filename)
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _clear_browser_state(
    data_dir: str | Path | None = None, state_filename: str = BROWSER_STATE_FILENAME
) -> None:
    try:
        path = _browser_state_path(data_dir, state_filename)
        if path.is_file():
            path.unlink()
    except OSError:
        pass


def stop_launched_browser(
    timeout: float = 10.0, exclude_pid: int | None = None, which: str = "all"
) -> bool:
    """Stop the automation Chrome we launched ourselves, nothing else.

    候选只来自几处：本进程的 _launched_browser 记录（只记工作浏览
    器）、落盘的 state 文件（工作浏览器 launched-browser.json、面
    板 panel-browser.json）。动手前先按 PID 查命令行，含专用配置
    目录或调试端口才杀；命令行对不上（PID 被复用、或根本不是我们
    的 Chrome）就跳过、只记日志。幂等：没拉起过、已经退了、重复调
    用都返回 True。
    which（v68）：'work' 只停工作浏览器，'panel' 只停面板实例，
    'all'（默认）两个都停。模式切换只停工作浏览器——面板绝不能
    跟着一起关；正常退出两个都停。
    exclude_pid（v30）：本次启动刚拉起的浏览器不杀——复用分支先拉
    了启动页、再停旧服务、再跑残留清理，清理走到这里时启动页 Chrome
    已在记录里；不排除就把它当残留杀掉（v29 启动页只活 2.75 秒的
    事故）。被排除的记录留着：内存记录恢复、state 文件不删，退出
    清理/下次启动再处理。
    """
    global _launched_browser
    candidates: list[dict[str, Any]] = []
    state_files: list[str] = []
    if which in ("all", "work"):
        if _launched_browser is not None:
            candidates.append(_launched_browser)
        state_files.append(BROWSER_STATE_FILENAME)
    if which in ("all", "panel"):
        state_files.append(PANEL_STATE_FILENAME)
    for state_filename in state_files:
        state = _read_browser_state(state_filename=state_filename)
        if state and all(state.get("pid") != cand.get("pid") for cand in candidates):
            candidates.append(state)
    if which in ("all", "work"):
        _launched_browser = None
    if not candidates:
        for state_filename in state_files:
            _clear_browser_state(state_filename=state_filename)
        return True
    ok = True
    skipped: list[dict[str, Any]] = []
    for cand in candidates:
        pid = cand.get("pid")
        if exclude_pid is not None and isinstance(pid, int) and pid == exclude_pid:
            skipped.append(cand)
            continue
        proc = cand.get("proc")
        if proc is not None:
            try:
                if proc.poll() is not None:
                    continue
            except Exception:
                pass
        if not isinstance(pid, int) or pid <= 0:
            ok = False
            continue
        info = _process_info(pid)
        if info is None:
            continue  # 进程已经不在了，不用杀。
        if not _matches_our_browser_markers(info.get("cmdline") or "", cand.get("profile_dir"), cand.get("port")):
            _logger.warning(
                "stop_launched_browser: pid=%s 的命令行不含我们的标记，不杀：%s",
                pid, (info.get("cmdline") or "")[:200],
            )
            ok = False
            continue
        if not _kill_process_tree(pid, timeout, proc=cand.get("proc")):
            _logger.warning("stop_launched_browser: pid=%s 没能停掉", pid)
            ok = False
    if skipped:
        # 本次启动刚拉起的浏览器：内存记录恢复，state 文件里若记的
        # 就是它也留着；别的候选该清的上面已经清了。
        for cand in skipped:
            if cand.get("proc") is not None:
                _launched_browser = cand
                break
        for state_filename in state_files:
            state_now = _read_browser_state(state_filename=state_filename)
            if state_now is None or state_now.get("pid") != exclude_pid:
                _clear_browser_state(state_filename=state_filename)
        return ok
    for state_filename in state_files:
        _clear_browser_state(state_filename=state_filename)
    return ok


def write_instance_file(data_dir: str | Path | None = None, pid: int | None = None, port: int = 8686) -> bool:
    """Record this service instance (pid + exe) in data/.instance.json.

    只有显式给了 data 目录或 state 文件可落盘时才写；写失败不挡启动。
    """
    if data_dir is None and not _state_file_enabled():
        return False
    try:
        path = _instance_path(data_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "pid": int(pid if pid is not None else os.getpid()),
            "executable": str(Path(sys.executable).resolve()),
            "port": int(port),
            "started_at": time.time(),
        }
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return True
    except (OSError, ValueError) as exc:
        _logger.warning("write_instance_file: 写实例文件失败：%s", exc)
        return False


def _read_instance_file(data_dir: str | Path | None = None) -> dict[str, Any] | None:
    try:
        path = _instance_path(data_dir)
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def clear_instance_file(data_dir: str | Path | None = None) -> None:
    """Remove the instance file (normal shutdown); never raises."""
    try:
        path = _instance_path(data_dir)
        if path.is_file():
            path.unlink()
    except OSError:
        pass


def _is_pid_our_exe(pid: int) -> bool:
    """True when pid is alive and belongs to our own exe/process.

    frozen 的 exe：ExecutablePath 必须等于当前 exe；开发环境：
    命令行里必须出现 bosshunter / jianli-lieshou（光是同一个
    python.exe 不算——别的 Python 程序也可能是它）。
    """
    info = _process_info(pid)
    if info is None:
        return False
    if getattr(sys, "frozen", False):
        exe = info.get("executable") or ""
        try:
            return bool(exe) and Path(exe).resolve() == Path(sys.executable).resolve()
        except OSError:
            return False
    cmdline = info.get("cmdline") or ""
    return "bosshunter" in cmdline or "jianli-lieshou" in cmdline


def _kill_processes_with_exe_under(install_dir: Path) -> bool:
    """POSIX fallback: kill processes whose exe lives under install_dir.

    Windows 走 updater._kill_install_dir_processes（与 bat 同款
    ExecutablePath 前缀规则）；这里只处理 /proc 能看到的系统。
    跳过自己。任何一步失败都只记日志、不抛异常。
    """
    if _is_windows():
        return False
    try:
        root = install_dir.resolve()
    except OSError:
        return False
    killed_any = False
    try:
        pids = [entry for entry in os.listdir("/proc") if entry.isdigit()]
    except OSError:
        return False
    for entry in pids:
        pid = int(entry)
        if pid == os.getpid():
            continue
        try:
            exe = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            continue
        try:
            if Path(exe).resolve().is_relative_to(root):
                if _kill_process_tree(pid):
                    killed_any = True
        except (OSError, ValueError):
            continue
    return killed_any


def cleanup_stale_browser_resources(data_dir: str | Path | None = None, port: int = 8686, install_dir: str | Path | None = None, exclude_pid: int | None = None) -> bool:
    """Startup sweep for leftovers of a previous run that was force-killed.

    只在确认没有活着的本程序实例后才动手，判定两者结合（任一成立
    就视为有实例在跑，跳过清理，绝不杀活实例）：
    ① data/.instance.json 里记的 PID 还活着且是我们的 exe；
    ② 我们自己的服务在当前端口上能应答（/api/health）。
    确认无实例后才清：杀安装目录下残留进程（ExecutablePath 在安装
    目录下，与 bat 同款规则）+ 按 state 文件杀我们拉起的 Chrome
    （同样先核对命令行）。必须在拉起任何新 runtime 之前跑、只跑一次；
    清完删掉陈旧 state 文件与实例文件。返回 True 表示清掉了东西。
    exclude_pid（v30）：本次启动刚拉起的浏览器 PID，不杀、不计入
    “清掉了东西”（见 stop_launched_browser）。
    """
    resolved = get_data_dir(data_dir)
    try:
        from bosshunter.app_window import is_our_service_alive

        if is_our_service_alive("127.0.0.1", port):
            return False
    except Exception:
        pass
    instance = _read_instance_file(resolved)
    if instance is not None:
        pid = instance.get("pid")
        if isinstance(pid, int) and _is_pid_our_exe(pid):
            return False
    cleaned = False
    target: Path | None = None
    if install_dir is not None:
        target = Path(install_dir)
    elif getattr(sys, "frozen", False):
        target = Path(sys.executable).resolve().parent
    # v68：工作浏览器与面板各记一个 state 文件，两个都要看——任一
    # 个有残留都算有证据，才扫安装目录。
    _state_now = _read_browser_state(resolved)
    _panel_state_now = _read_browser_state(resolved, PANEL_STATE_FILENAME)
    had_browser_state = (
        (_state_now is not None and _state_now.get("pid") != exclude_pid)
        or (_panel_state_now is not None and _panel_state_now.get("pid") != exclude_pid)
        or (_launched_browser is not None and _launched_browser.get("pid") != exclude_pid)
    )
    # v35：没证据就别扫安装目录——正常退出后实例文件与浏览器
    # state 都已清掉，安装目录里不可能有残留；每次启动都跑一次
    # PowerShell 全进程枚举（Get-CimInstance Win32_Process）+
    # 固定睡 1 秒，慢机器上窗口要晚几秒才出现。残留只可能来自
    # 上次没正常退出：那时实例文件一定还在（只有正常退出才会清
    # 掉它），或浏览器 state 文件还在；两个都没有就直接跳过这一扫。
    # 运行组件 node.exe 孤儿也没有自己的 state 文件，但它只会在
    # exe 被强杀后留下，那时实例文件也一定还在，不会漏扫。
    # 例外：手动删了 data/、或换了数据目录启动，孤儿可能没证据——
    # 漏掉也只影响更新换文件那一步（bat 的 :procsweep 还会再扫），
    # 不影响本次启动。
    if target is not None and (instance is not None or had_browser_state):
        try:
            if _is_windows():
                from bosshunter.updater import _kill_install_dir_processes

                # 排除当前 PID：启动清理时当前进程自己就是安装目录里
                # 的新 exe，不排除会自杀。换文件的 bat 是 cmd.exe、
                # 不在安装目录里，不会被这条规则碰到。
                if _kill_install_dir_processes(target, exclude_pid=os.getpid()):
                    cleaned = True
            else:
                if _kill_processes_with_exe_under(target):
                    cleaned = True
        except Exception as exc:
            _logger.warning("cleanup_stale_browser_resources: 清安装目录残留失败：%s", exc)
    try:
        stop_launched_browser(exclude_pid=exclude_pid)
    except Exception as exc:
        _logger.warning("cleanup_stale_browser_resources: 清残留 Chrome 失败：%s", exc)
    else:
        cleaned = cleaned or had_browser_state
    if instance is not None:
        clear_instance_file(resolved)
        cleaned = True
    return cleaned


def shutdown_browser_resources(timeout: float = 10.0) -> bool:
    """Unified cleanup for every normal exit path: runtime + our Chrome.

    停运行组件 node 进程树（stop_runtime）+ 停我们拉起的自动化
    Chrome（stop_launched_browser），再清实例文件。幂等、失败只记
    日志不抛异常——atexit/信号处理里抛异常只会把退出本身搞砸。
    """
    ok = True
    try:
        if not stop_runtime(timeout):
            ok = False
    except Exception as exc:
        _logger.warning("shutdown_browser_resources: 停 runtime 失败：%s", exc)
        ok = False
    try:
        if not stop_launched_browser(timeout):
            ok = False
    except Exception as exc:
        _logger.warning("shutdown_browser_resources: 停自动化 Chrome 失败：%s", exc)
        ok = False
    try:
        clear_instance_file()
    except Exception:
        pass
    return ok


def _relaunch_for_mode(
    browser: dict[str, Any],
    target_url: str | None,
    headless: bool | None,
    want_headless: bool,
    wait_seconds: float,
) -> bool:
    """Stop our work browser and relaunch it in the wanted mode (v69).

    launch_debuggable_browser 自己会判断：我们的实例在跑、模式不
    对就先停掉再按新模式重拉（同一配置目录，登录态不丢）。重拉后
    重起一次代理（我们的新端口排在扫描最前面），再轮询核对代理实
    际连上的模式——旧实例还没死透、代理一时还连着它时多等一会儿，
    等满 wait_seconds 还核对不上才报失败，不谎称已切换。
    """
    if not launch_debuggable_browser(browser, target_url=target_url, headless=headless):
        return False
    _reconnect_runtime_to_our_port(browser)
    deadline = time.time() + max(0.0, float(wait_seconds))
    while True:
        if runtime_targets(browser) is not None and _proxy_in_wanted_mode(browser, want_headless):
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.5)


def ensure_runtime(config: dict[str, Any] | None = None, wait_seconds: float = 15.0, allow_launch: bool = True, target_url: str | None = None, headless: bool | None = None) -> bool:
    """Ensure the local Browser Runtime is ready for page operations.

    启动连接失败时自动重试一次（重试间隔 3 秒），重试仍失败才返回错误；
    端口回退逻辑不变。配置本身就不允许自启（runtime 非 builtin 或
    auto_start_proxy 关闭）时不重试——那不是一次可以恢复的失败。
    allow_launch=False 时只连已有的可调试浏览器，绝不替用户拉新窗口
    （后台巡检、检测用）；重试那次也不再重复拉起，刚拉起的浏览器还在启动中。
    target_url：需要拉起时直接打开的目标页（去登录的登录页）；不给时
    才用 data: 说明起始页兜底。
    headless（v68）：本次要的浏览器模式，True=静默无窗口，False=可见；
    None 时按开关/配置现算。去登录传 False 强制可见。
    """
    if _ensure_runtime_attempt(config, wait_seconds, allow_launch, target_url, headless):
        return True
    browser = get_browser_config(config)
    if browser.get("runtime") != "builtin" or not browser.get("auto_start_proxy", True):
        return False
    # v69：第一次失败时代理已经连着我们自己的实例、只是模式不对——
    # 重试不许拉起，也修不好模式，别让重试的旧行为（目标在就返回
    # True）把一次模式切换失败谎报成成功。模式对 / 分不清时照旧重试。
    want_headless = headless if headless is not None else get_desired_headless(config)
    if (
        runtime_targets(browser) is not None
        and _proxy_on_our_browser(browser)
        and not _proxy_on_our_browser_in_right_mode(browser, want_headless)
    ):
        return False
    time.sleep(3)
    if not _ensure_runtime_attempt(config, wait_seconds, False, None, headless):
        return False
    # v69：重试不许拉起，模式修不好——重试成功也可能是旧行为（目标在
    # 就返回 True）把一次模式切换失败谎报成成功；代理已证明连着错模
    # 式的浏览器时，照实报失败。健康信息不明时不拦（重试的慢启动
    # 恢复不受影响）。
    if _proxy_in_proven_wrong_mode(browser, want_headless):
        return False
    return True


def _ensure_runtime_attempt(config: dict[str, Any] | None = None, wait_seconds: float = 15.0, allow_launch: bool = True, target_url: str | None = None, headless: bool | None = None) -> bool:
    """One attempt to bring the local Browser Runtime up."""
    global _task_browser_was_up
    browser = get_browser_config(config)
    want_headless = headless if headless is not None else get_desired_headless(config)
    if runtime_targets(browser) is not None:
        if _proxy_on_our_browser_in_right_mode(browser, want_headless):
            if _task_no_relaunch:
                _task_browser_was_up = True
            set_browser_config(browser)
            return True
        if want_headless and allow_launch and _proxy_on_foreign_browser(browser):
            # v68：代理确实连着外来实例：静默必须跑在自己的无头实例
            # 里，先把代理的扫描顺序调成我们的端口在先，再往下走
            # （重）拉流程。健康信息问不到时不折腾——目标已经在，
            # 代理是通的，按旧行为直接用；检测模式不许拉起时也不动。
            _reconnect_runtime_to_our_port(browser)
        elif allow_launch and not _task_no_relaunch and _proxy_on_our_browser(browser):
            # v69：代理连着我们自己的实例、但模式不对——停旧实例、按
            # 要的模式重拉（与 launch_debuggable_browser 同款逻辑，
            # 同一配置目录，登录态不丢），再核对实际模式；核对不上
            # 就报失败，不再直接 return True。检测模式
            # （allow_launch=False）绝不拉起；任务跑着时
            # （_task_no_relaunch）不重拉，改模式等任务结束再切。
            if _relaunch_for_mode(browser, target_url, headless, want_headless, wait_seconds):
                set_browser_config(browser)
                return True
            return False
        else:
            # 可见模式：沿用旧行为，代理连着什么就用什么。静默模式
            # 下健康信息不明（或检测模式不许拉起、任务跑着）时也一
            # 样：目标已经在，代理是通的，不折腾。
            if _task_no_relaunch:
                _task_browser_was_up = True
            set_browser_config(browser)
            return True
    if browser.get("runtime") != "builtin":
        return False
    if not browser.get("auto_start_proxy", True):
        return False
    if not allow_launch:
        # v25：检测模式绝不为检测拉起任何东西——不调 start_runtime、
        # 不调 launch_debuggable_browser，只等现成的 runtime 在
        # wait_seconds 内出现。ensure_runtime 的重试那次传的就是
        # False：第一次（True）已经把 runtime 拉起来了，重试只等
        # targets 出现，不受影响；第一次在 start_runtime 之前就失败
        # 时，重试也只是等一轮、返回 False，和以前结果一致。
        return _wait_for_targets(browser, wait_seconds)
    node = check_node_available()
    if not node.get("available"):
        return False

    health = runtime_health(browser)
    host = browser.get("proxy_host", "127.0.0.1")
    port = int(browser.get("proxy_port", 3456))
    # Swap ports when the configured one serves a foreign runtime, or when
    # nothing responds and the port cannot be bound at all (e.g. Windows
    # reserved port ranges that shift after every reboot).
    needs_fallback = (health is not None and health.get("runtime") != "bosshunter") or (
        health is None and not _is_port_available(host, port)
    )
    if needs_fallback:
        fallback_port = _find_available_runtime_port(browser)
        if fallback_port is None:
            return False
        _switch_runtime_port(config, browser, fallback_port)

    start_runtime(browser, str(node.get("executable") or "node"))
    # 本来就要拉浏览器时不等满 15 秒：等 5 秒看有没有现成可调试的，
    # 没有就直接拉起；不拉时保持原来的等待时长。
    first_wait = min(wait_seconds, 5.0) if wait_seconds > 0 else wait_seconds
    if _wait_for_targets(browser, first_wait):
        if _task_no_relaunch:
            _task_browser_was_up = True
        if want_headless and _proxy_on_foreign_browser(browser):
            # v68：代理确实连上了外来实例：静默不能跑在别人浏览器里
            # ——调顺序、重起代理，再往下拉自己的实例（下面 launch
            # 那支会处理，拉完再核对一次）。健康信息问不到时不折腾，
            # 目标已经在，代理是通的。
            _reconnect_runtime_to_our_port(browser)
        else:
            return True
    if _task_no_relaunch and _task_browser_was_up:
        # v61：任务进行中浏览器没了（用户关了窗口，或 Chrome 自己退了），
        # 不要重新拉起——任务会干净停下并告诉用户浏览器已被关闭；去登录
        # 等任务外操作不受影响（那时 _task_no_relaunch 是 False）。
        return False
    if launch_debuggable_browser(browser, target_url=target_url, headless=headless):
        if _task_no_relaunch:
            _task_browser_was_up = True
        if not _wait_for_targets(browser, wait_seconds):
            return False
        if want_headless and _proxy_on_foreign_browser(browser):
            # v68：代理在拉起前就连上了外来实例，缓存的连接不会自己换
            # 地方——重起一次代理（我们的实例已在，新代理按顺序先连它），
            # 再核对一次。健康信息问不到时不折腾：刚拉起的实例在，
            # 目标也在。
            _reconnect_runtime_to_our_port(browser)
            if not _wait_for_targets(browser, wait_seconds):
                return False
        return _verify_proxy_on_our_browser(browser, want_headless)
    return False


__all__ = [
    "set_browser_config",
    "get_browser_config",
    "get_runtime_url",
    "get_runtime_script_path",
    "get_browser_profile_dir",
    "get_panel_profile_dir",
    "pick_chrome_debug_port",
    "pick_panel_debug_port",
    "set_desired_headless",
    "get_desired_headless",
    "get_work_browser_status",
    "launch_debuggable_browser",
    "check_node_available",
    "runtime_health",
    "is_bosshunter_runtime",
    "runtime_targets",
    "start_runtime",
    "stop_runtime",
    "ensure_runtime",
    "set_data_dir",
    "get_data_dir",
    "stop_launched_browser",
    "shutdown_browser_resources",
    "set_task_browser_no_relaunch",
    "task_browser_gone",
    "ensure_local_no_proxy",
    "write_instance_file",
    "clear_instance_file",
    "cleanup_stale_browser_resources",
]
