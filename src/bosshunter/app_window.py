"""Standalone app window: open the panel in a browser --app window.

The panel is a local web page; opening it in a normal browser tab works
but it competes with the user's tabs. An --app window (Edge/Chrome
--app=<url>) looks like a desktop app: no address bar, no bookmarks bar,
no extra tabs. The window title comes from the page <title> (简历猎手);
the window icon is the browser's own -- --app mode takes the browser
executable's icon and there is no light way to override it, so we accept
browser icon + "简历猎手" title instead of a heavy workaround.

Two instances since v68: the --app window runs in its OWN Chrome
instance -- a dedicated panel profile (~/.jianli-lieshou/panel-profile)
and its own debug port (pick_panel_debug_port) -- separate from the
work browser (browser-profile + chrome_ports). The split is what makes
the silent mode possible: the work browser can run --headless=new (no
window at all) while the panel stays visible, and switching modes
relaunches only the work browser (same profile, login state kept)
without touching the panel. Before v68 they shared one instance, so
killing the work browser killed the panel too, and a headless work
browser would have taken the panel window down with it. The panel
profile only holds three small UI states (tour done, skipped update
version, interview-prep address); moving it resets those once.
Before v27 the --app window used NO --user-data-dir and NO
--remote-debugging-port, so it ran in the browser's default profile --
a different process from the login browser, two taskbar icons,
desynced state.

Closing the app window exits the whole program (v25): the service
used to keep running in the background after the window closed, which
left the runtime node and the automation Chrome orphaned in Task
Manager. Now run_server watches the held --app handle and, once it
has lived past a short grace period and then exits, shuts the runtime
and our automation Chrome down and exits the process. Two wrinkles
with one shared instance (v27):
- A Chrome launched with --remote-debugging-port can stay alive after
  its last window closes, so the held handle may never exit -- the
  watcher ALSO watches the panel tab itself over the debug port
  (/json/list): once the panel tab has been seen and then disappears,
  that is a close too.
- When Chrome hands the --app URL to an already-running instance, the
  Popen handle exits at once; the watcher then switches to tab-only
  mode instead of giving up (the panel tab lives in that instance).
  If the panel tab never shows up there within 60 seconds, it gives up.
  Closing the window never deletes the browser profile.
"""

import http.server
import json
import logging
import os
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

_logger = logging.getLogger(__name__)

# CREATE_NO_WINDOW 的真实值；Linux/macOS 上 subprocess 没有这个属性，
# fallback 写死真实值，传了也会被忽略，测试还能断言到。
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

_APP_WINDOW_PROC: subprocess.Popen | None = None
# --app 窗口拉起时的单调时钟（watch_app_window_close 用它算窗口活了
# 多久，过滤 Chrome 把 --app 交给已在跑实例时的“立刻退出”假信号）。
_APP_WINDOW_STARTED_AT: float | None = None
# --app 窗口用的调试端口与面板地址（watch_app_window_close 的标签页
# 检测用：带调试端口的 Chrome 关掉最后一个窗口后进程可能还留着，
# 只看句柄就看不到关窗；面板标签页没了才是真关窗）。
_APP_WINDOW_DEBUG_PORT: int | None = None
_APP_WINDOW_URL: str | None = None
# 启动页地址（v28）：窗口先开启动页时记这里；watch 的标签页检测
# 要认启动页标签（见 watch_app_window_close）。
_APP_WINDOW_SPLASH_URL: str | None = None
# 启动失败标记文件名（v29）：run_server / launcher 在 data/ 下写
# .startup-failed.json，启动页服务的 /splash-health 读到它就向页面
# 报 failed，页面不再无限轮询。
STARTUP_FAILURE_FILENAME = ".startup-failed.json"
# 启动失败标记文件的路径（v29）：run_server 在拉启动页前经
# set_splash_failure_marker_path 记在这里，launch_splash_window
# 再把它传给启动页服务。
_SPLASH_FAILURE_MARKER_PATH = None
# launch_splash_window 最近一次是否连窗口都没拉起来（v29）：
# 只有 launch_app_window 抛异常才置 True；走 webbrowser 回落
# 也算拉起来了（窗口已经开了，只是没有句柄）。
_LAST_SPLASH_LAUNCH_FAILED = False
# 启动页当前阶段文案（v30）：run_server 在清理/绑定等关键点上调
# set_splash_stage 更新，启动页 /splash-health 把它带回页面显示，
# 用户能看到现在卡在哪一步，而不是一直只有一句“正在等本地服务起来…”。
_SPLASH_STAGE = "正在等本地服务起来…"


def set_splash_stage(text: str) -> None:
    """Set the stage line the splash page shows (v30). Never raises."""
    global _SPLASH_STAGE
    try:
        if text:
            _SPLASH_STAGE = str(text)
    except Exception:
        pass


def get_splash_stage() -> str:
    """Return the current splash stage line (v30)."""
    return _SPLASH_STAGE


def set_splash_failure_marker_path(path) -> None:
    """Set the startup-failure marker path the splash server should read (v29)."""
    global _SPLASH_FAILURE_MARKER_PATH
    _SPLASH_FAILURE_MARKER_PATH = path


def last_splash_launch_failed() -> bool:
    """True when the last launch_splash_window call failed to open any window (v29)."""
    return _LAST_SPLASH_LAUNCH_FAILED


def read_startup_failure(marker_path) -> str | None:
    """Return the recorded startup-failure message, or None when no failure is recorded.

    只读标记文件里的 message/reason，永不抛异常。标记不存在、
    读不懂、没有 message 都返回 None——调用方按“没有失败”处理。
    """
    if marker_path is None:
        return None
    try:
        data = json.loads(Path(marker_path).read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    message = data.get("message") or data.get("reason") or ""
    text = str(message).strip()
    return text if text else "启动失败"


def get_app_window_splash_url() -> str | None:
    """Return the splash URL the --app window was launched with, if any."""
    return _APP_WINDOW_SPLASH_URL


def get_app_window_debug_port() -> int | None:
    """Return the debug port the --app window was launched with, if any."""
    return _APP_WINDOW_DEBUG_PORT


def get_app_window_url() -> str | None:
    """Return the panel URL the --app window was launched with, if any."""
    return _APP_WINDOW_URL


# ---------------------------------------------------------------------------
# 窗口尺寸与位置记忆（v32，lucky 2026-11-21 14:23 定）
#
# 现状核实：launch_app_window 之前完全不传 --window-size /
# --window-position，窗口尺寸全由 Chrome 默认决定；--app 窗口与工作
# 浏览器共用一个 Chrome 实例（v27），窗口标题就是页面 <title>。
#
# 记忆落点：
# - 启动：launch_app_window 按“上次保存的几何（校验过）或默认几何”
#   给新窗口加 --window-size/--window-position。Chrome 把 --app 交给
#   已在跑的实例时会忽略这两个参数——那个窗口已有自己的尺寸，关窗
#   时由监视线程保存，不挡开窗。
# - 保存：关窗那一刻窗口已经没了，事后问不到尺寸，所以不能只在关窗
#   时保存。watch_app_window_close 在监视循环里每隔几秒问一次当前
#   窗口外框（Win32 EnumWindows 按标题找，优先匹配我们拉起的 Chrome
#   进程），变了才写盘；崩溃/强杀也最多丢一个保存间隔内的最后一次
#   调整。进程正常退出（atexit/SIGINT/SIGTERM）时 _install_shutdown_hooks
#   的清理函数里也会再记一次（见 web/server.py）。
# - 持久化：data/window-geometry.json（robocopy 换版 /XD data，不会被
#   更新覆盖）。原子写（同目录 tmp + os.replace），损坏/缺字段绝不
#   影响启动——读不懂就当没有记录，用默认几何。
# - 非 Windows（Linux CI / macOS）：拿不到工作区、问不到窗口外框，
#   全部函数返回 None/False，不加启动参数、不写文件、不抛异常。
# - 已知口径差：GetWindowRect 是物理像素，Chrome --window-size 在
#   Windows 缩放 ≠100% 时按 DIP 计，恢复尺寸在高缩放屏上可能有少量
#   偏差；校验只保证窗口在可见屏幕内、可用，不保证逐像素一致。
# ---------------------------------------------------------------------------

WINDOW_GEOMETRY_FILENAME = "window-geometry.json"
# 最小尺寸（按面板真实布局量出来的，不是拍脑袋）：
# 侧边栏在 ≥768px 视口时是 240px（md:w-60），<768px 时是图标栏 64px；
# 内容区是双列统计卡片 + 岗位列表，低于约 700px 内容宽就被挤成单列、
# 横向局促；1024 - 240（侧边栏）- 48（main 两边内边距）= 736px 内容宽，
# 刚好放得下双列卡片。高度 640：顶栏约 56 + 统计卡片约 110，剩下约
# 430px 能看到几行岗位/监控内容；再矮就只剩顶栏加一两行，全是滚动。
# 1920x1080 屏：工作区约 1920x1040，1/3 是 640x346，小于最小值，
# 会被顶到 1024x640——这就是默认尺寸比“1/3”大的原因。
WINDOW_MIN_WIDTH = 1024
WINDOW_MIN_HEIGHT = 640
# 校验“窗口还在屏幕上”的底线：至少这么大一块可见，用户才抓得到、
# 拖得回。小于它就当跑出屏幕外，回退默认几何。
_MIN_VISIBLE_WIDTH = 200
_MIN_VISIBLE_HEIGHT = 120
# 面板 --app 窗口的标题（页面 <title>）与启动页标题。
_APP_WINDOW_TITLE = "简历猎手"
_SPLASH_WINDOW_TITLE = "简历猎手正在启动"

# v33：我们拉起的 Chrome 实例的界面语言（只影响 --app 窗口与工作
# 浏览器共用的这一个专用配置目录实例，见模块 docstring 的 v27）。
# v34：X 的 beforeunload 通用确认框已经彻底去掉（前端不再注册
# beforeunload），--lang=zh-CN 留着只为让这个专用实例的 Chrome
# 界面（菜单、提示语）保持中文，不动用户日常用的 Chrome。
# Chromium 取界面语言的顺序是命令行 --lang > 配置偏好 > 系统语言，
# 所以先拉起实例的那次启动必须带上它——launch_debuggable_browser
# 那边也加了同一参数（哪边先拉起实例，哪边定语言）。
_CHROME_UI_LANG_ARGS = ["--lang=zh-CN"]

# v61：面板 --app 窗口也不许走系统代理/VPN（同 launch_debuggable_browser
# 那边的 _CHROME_NO_PROXY_ARGS）：面板地址是本机 127.0.0.1:8686，系统
# 代理一开就可能被送进 VPN 代理，面板打不开或变慢；--no-proxy-server
# 让这个 Chrome 实例直连。
_CHROME_NO_PROXY_ARGS = ["--no-proxy-server"]

# 几何文件路径（run_server 起服务时经 set_window_geometry_path 配成
# DATA_DIR/window-geometry.json；没配好时不保存、启动也不加参数）。
_WINDOW_GEOMETRY_PATH = None
# 监视循环里两次保存尝试之间的间隔（秒）：太密是无用功，太稀则崩溃
# 时丢的调整太多；5 秒是折中。
_GEOMETRY_SAVE_INTERVAL_SECONDS = 5.0


def set_window_geometry_path(path) -> None:
    """Set the window-geometry file path (DATA_DIR/window-geometry.json). Never raises."""
    global _WINDOW_GEOMETRY_PATH
    try:
        _WINDOW_GEOMETRY_PATH = Path(path) if path is not None else None
    except Exception:
        _WINDOW_GEOMETRY_PATH = None


def get_window_geometry_path():
    """Return the configured window-geometry file path, or None when unset."""
    return _WINDOW_GEOMETRY_PATH


def _is_int(value) -> bool:
    # bool 是 int 的子类，True/False 当宽高是脏数据，必须排除。
    return isinstance(value, int) and not isinstance(value, bool)


def _rect_overlap(a, b):
    """Return the (width, height) of the intersection of two (x, y, w, h) rects."""
    x = max(a[0], b[0])
    y = max(a[1], b[1])
    return (
        max(0, min(a[0] + a[2], b[0] + b[2]) - x),
        max(0, min(a[1] + a[3], b[1] + b[3]) - y),
    )


def _clamp_geometry_to_area(geometry: dict, area) -> dict:
    """Clamp a geometry dict so it fits inside one work area (x, y, w, h).

    宽高超出工作区就缩到工作区大小（但不低于最小值，除非工作区本身
    就比最小值小——小屏上宁可占满工作区也不回默认）；位置超出就拉回
    工作区内。调用前 geometry 必须已通过基础校验。
    """
    width = min(geometry["width"], area[2])
    height = min(geometry["height"], area[3])
    if area[2] >= WINDOW_MIN_WIDTH:
        width = max(width, WINDOW_MIN_WIDTH)
    if area[3] >= WINDOW_MIN_HEIGHT:
        height = max(height, WINDOW_MIN_HEIGHT)
    x = min(max(geometry["x"], area[0]), area[0] + max(0, area[2] - width))
    y = min(max(geometry["y"], area[1]), area[1] + max(0, area[3] - height))
    return {"x": x, "y": y, "width": width, "height": height}


def get_monitor_work_areas():
    """Return the work area (x, y, w, h) of every monitor, primary first.

    Windows 上用 EnumDisplayMonitors + GetMonitorInfo 拿每块屏的 rcWork
    （可用区域，已排除任务栏）；非 Windows 或任何一步失败返回 None。
    顺序：主屏在第一位，其余按枚举顺序。永不抛异常。
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _Rect(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        class _MonitorInfo(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", _Rect),
                ("rcWork", _Rect),
                ("dwFlags", wintypes.DWORD),
            ]

        user32 = ctypes.windll.user32
        areas = []
        primary = []

        def _enum_proc(hmonitor, _hdc, _rect, _data):
            info = _MonitorInfo()
            info.cbSize = ctypes.sizeof(_MonitorInfo)
            if not user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
                return 1
            work = (
                info.rcWork.left,
                info.rcWork.top,
                info.rcWork.right - info.rcWork.left,
                info.rcWork.bottom - info.rcWork.top,
            )
            if work[2] <= 0 or work[3] <= 0:
                return 1
            if info.dwFlags & 1:  # MONITORINFOF_PRIMARY
                primary.append(work)
            else:
                areas.append(work)
            return 1

        callback = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HMONITOR,
            wintypes.HDC,
            ctypes.POINTER(_Rect),
            wintypes.LPARAM,
        )(_enum_proc)
        if not user32.EnumDisplayMonitors(None, None, callback, 0):
            return None
        all_areas = primary + areas
        return all_areas or None
    except Exception:
        return None


def get_primary_work_area():
    """Return the primary monitor's work area (x, y, w, h), or None.

    先走 get_monitor_work_areas（主屏在第一位）；拿不到时退到
    SystemParametersInfo(SPI_GETWORKAREA)。非 Windows 返回 None。
    永不抛异常。
    """
    try:
        areas = get_monitor_work_areas()
        if areas:
            return areas[0]
    except Exception:
        pass
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _Rect(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        rect = _Rect()
        if not ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
            return None
        width = rect.right - rect.left
        height = rect.bottom - rect.top
        if width <= 0 or height <= 0:
            return None
        return (rect.left, rect.top, width, height)
    except Exception:
        return None


def default_window_geometry(work_area) -> dict | None:
    """Return the default geometry for a work area (x, y, w, h), or None.

    口径（lucky 原话“宽高约为屏幕可用宽高的 1/3 缩放基准”）：
    宽高各取工作区宽高的 1/3，再用最小尺寸顶上去（1920x1080 上
    640x346 会被顶到 1024x640，见 WINDOW_MIN_WIDTH 的注释）；
    工作区比最小值还小时就占满工作区；居中显示。work_area 为
    None 时返回 None（调用方不加启动参数）。永不抛异常。
    """
    if work_area is None:
        return None
    try:
        x0, y0, area_w, area_h = (int(v) for v in work_area)
    except Exception:
        return None
    if area_w <= 0 or area_h <= 0:
        return None
    width = max(WINDOW_MIN_WIDTH, area_w // 3)
    height = max(WINDOW_MIN_HEIGHT, area_h // 3)
    width = min(width, area_w)
    height = min(height, area_h)
    x = x0 + max(0, (area_w - width) // 2)
    y = y0 + max(0, (area_h - height) // 2)
    return {"x": x, "y": y, "width": width, "height": height}


def load_window_geometry(path=None):
    """Load the saved window geometry, or None when there is none usable.

    文件不存在、读不懂（损坏的 JSON）、不是 dict、字段缺失或类型不
    对，都返回 None——调用方回退默认几何，绝不报错、不卡启动。
    只做基础类型校验（四个字段都是 int、宽高为正）；屏幕范围校验
    在 validate_window_geometry 里做（要知道当前各屏工作区）。
    path 为空时用已配置的路径；都没配返回 None。
    """
    if path is None:
        path = _WINDOW_GEOMETRY_PATH
    if path is None:
        return None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    try:
        geometry = {
            "x": data["x"],
            "y": data["y"],
            "width": data["width"],
            "height": data["height"],
        }
    except Exception:
        return None
    if not all(_is_int(v) for v in geometry.values()):
        return None
    if geometry["width"] <= 0 or geometry["height"] <= 0:
        return None
    return geometry


def validate_window_geometry(geometry, work_areas=None):
    """Validate a saved geometry against the current monitors.

    返回可用的几何（必要时把尺寸/位置钳进重叠最多的那块屏的工作区），
    否则返回 None（调用方回退默认几何）：
    - geometry 不是 dict / 字段缺失 / 类型不对 / 宽高非正 → None；
    - 宽高小于最小尺寸 → None（lucky 要求：过小直接回默认，不硬顶）；
    - 在任何一块屏的工作区上可见部分都小于 200x120 → None
      （切屏/分辨率变化后窗体跑出屏幕外，回默认）；
    - 位置在屏内、尺寸超出工作区 → 尺寸钳进工作区（保留用户尺寸意图）。
    work_areas 为 None 时调 get_monitor_work_areas()；拿不到（非
    Windows）时只做基础校验、原样返回。永不抛异常。
    """
    if not isinstance(geometry, dict):
        return None
    try:
        checked = {
            "x": geometry["x"],
            "y": geometry["y"],
            "width": geometry["width"],
            "height": geometry["height"],
        }
    except Exception:
        return None
    if not all(_is_int(v) for v in checked.values()):
        return None
    if checked["width"] <= 0 or checked["height"] <= 0:
        return None
    if checked["width"] < WINDOW_MIN_WIDTH or checked["height"] < WINDOW_MIN_HEIGHT:
        return None
    if work_areas is None:
        try:
            work_areas = get_monitor_work_areas()
        except Exception:
            work_areas = None
    if not work_areas:
        return checked
    rect = (checked["x"], checked["y"], checked["width"], checked["height"])
    best_area = None
    best_visible = 0
    for area in work_areas:
        try:
            overlap_w, overlap_h = _rect_overlap(rect, area)
        except Exception:
            continue
        visible = overlap_w * overlap_h
        if visible > best_visible:
            best_visible = visible
            best_area = area
    if best_area is None:
        return None
    overlap_w, overlap_h = _rect_overlap(rect, best_area)
    if overlap_w < _MIN_VISIBLE_WIDTH or overlap_h < _MIN_VISIBLE_HEIGHT:
        return None
    return _clamp_geometry_to_area(checked, best_area)


def resolve_window_geometry(work_areas=None, path=None):
    """Return the geometry to launch the window with, or None.

    优先用上次保存的（校验过：无效/越界/过小就丢掉）；没有可用记录
    就用默认几何（工作区约 1/3、最小尺寸顶底、居中）。拿不到任何
    工作区信息（非 Windows）时返回 None，调用方不加启动参数。
    永不抛异常。
    """
    try:
        if work_areas is None:
            work_areas = get_monitor_work_areas()
        if not work_areas:
            return None
        saved = load_window_geometry(path)
        if saved is not None:
            valid = validate_window_geometry(saved, work_areas)
            if valid is not None:
                return valid
        return default_window_geometry(work_areas[0])
    except Exception:
        return None


def window_size_args(geometry) -> list:
    """Return Chrome --window-size/--window-position args for a geometry.

    geometry 为 None 时返回 []。宽高/坐标不是 int 时也返回 []，
    绝不把脏数据拼进启动参数。永不抛异常。
    """
    if not isinstance(geometry, dict):
        return []
    try:
        x, y = geometry["x"], geometry["y"]
        width, height = geometry["width"], geometry["height"]
    except Exception:
        return []
    if not all(_is_int(v) for v in (x, y, width, height)):
        return []
    if width <= 0 or height <= 0:
        return []
    return [f"--window-size={width},{height}", f"--window-position={x},{y}"]


def save_window_geometry(path, geometry) -> bool:
    """Atomically save a window geometry dict. Return True on success.

    只存 x/y/width/height 四个 int + version + saved_at；宽高非正、
    类型不对、路径没给、写盘失败都返回 False，永不抛异常。写同目录
    tmp 文件再 os.replace，保证文件损坏时旧文件还在、且读到的要么是
    完整旧文件、要么是完整新文件（没有写一半的 JSON）。
    path 为 None 时用已配置的路径；都没配返回 False。
    """
    if path is None:
        path = _WINDOW_GEOMETRY_PATH
    if path is None or not isinstance(geometry, dict):
        return False
    try:
        checked = {
            "x": geometry["x"],
            "y": geometry["y"],
            "width": geometry["width"],
            "height": geometry["height"],
        }
    except Exception:
        return False
    if not all(_is_int(v) for v in checked.values()):
        return False
    if checked["width"] <= 0 or checked["height"] <= 0:
        return False
    try:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "x": checked["x"],
            "y": checked["y"],
            "width": checked["width"],
            "height": checked["height"],
            "saved_at": int(time.time()),
        }
        tmp_path = target.with_name(target.name + ".tmp")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_path, target)
        return True
    except Exception:
        return False


def _query_app_window_bounds():
    """Return the current --app window's outer rect (x, y, w, h), or None.

    只在 Windows 上工作：EnumWindows 找可见、未最小化、标题是
    “简历猎手”（面板）或“简历猎手正在启动…”（启动页）的窗口；
    有多个时优先匹配我们拉起的 Chrome 进程（_APP_WINDOW_PROC），
    否则取第一个。拿不到（非 Windows、窗口已关、枚举失败）返回
    None。永不抛异常。
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _Rect(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        user32 = ctypes.windll.user32
        candidates = []  # (pid, x, y, w, h)
        our_pid = None
        try:
            proc = _APP_WINDOW_PROC
            if proc is not None and proc.poll() is None:
                our_pid = proc.pid
        except Exception:
            our_pid = None

        def _enum_proc(hwnd, _data):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return 1
                if user32.IsIconic(hwnd):
                    return 1
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return 1
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value or ""
                if title != _APP_WINDOW_TITLE and not title.startswith(_SPLASH_WINDOW_TITLE):
                    return 1
                rect = _Rect()
                if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                    return 1
                width = rect.right - rect.left
                height = rect.bottom - rect.top
                if width <= 0 or height <= 0:
                    return 1
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                candidates.append((pid.value, rect.left, rect.top, width, height))
            except Exception:
                pass
            return 1

        callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(_enum_proc)
        if not user32.EnumWindows(callback, 0):
            return None
        if not candidates:
            return None
        if our_pid is not None:
            for pid, x, y, width, height in candidates:
                if pid == our_pid:
                    return (x, y, width, height)
        _pid, x, y, width, height = candidates[0]
        return (x, y, width, height)
    except Exception:
        return None


def save_current_window_geometry(path=None, _query_bounds=None) -> bool:
    """Query the live --app window and save its bounds. Return True on save.

    问不到窗口（已关、非 Windows、枚举失败）或外框不合法时返回
    False，什么都不写。永不抛异常。_query_bounds 只给测试注入。
    """
    try:
        query = _query_bounds or _query_app_window_bounds
        bounds = query()
    except Exception:
        return False
    if bounds is None:
        return False
    try:
        x, y, width, height = (int(v) for v in bounds)
    except Exception:
        return False
    if width <= 0 or height <= 0:
        return False
    return save_window_geometry(path, {"x": x, "y": y, "width": width, "height": height})


def _open_local_url(req: urllib.request.Request, timeout: float):
    """Open a loopback URL without any proxy (v61).

    urllib 默认读系统代理（Windows 上还会读注册表里的 Internet 设置）：
    用户电脑上的 VPN 一开，本机回环（面板 127.0.0.1:8686、Chrome 调试
    端口）就可能被送进 VPN 代理，连不上或超时。ProxyHandler({}) 就是
    “直连、不认任何代理”。只用于本机地址，外网请求不走这里。
    """
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return opener.open(req, timeout=timeout)


def is_our_service_alive(host: str = "127.0.0.1", port: int = 8686, timeout: float = 1.0) -> bool:
    """Return True when our own panel service already answers on host:port.

    Used at startup: if the previous run's service is still there, just
    open a window onto it instead of starting a second service (which
    would fail to bind the port). Only our own /api/health counts --
    a foreign program squatting on the port must not be mistaken for us.
    Never raises.
    v37：默认超时 2.0 秒→1.0 秒——本机回环上连接拒绝只要约 30ms，
    只有端口有人占着却不回包时才会等满超时；1 秒足够，2 秒是白等。
    """
    try:
        req = urllib.request.Request(f"http://{host}:{port}/api/health", method="GET")
        with _open_local_url(req, timeout) as resp:
            data = json.load(resp)
    except Exception:
        return False
    return (
        isinstance(data, dict)
        and data.get("status") == "ok"
        and isinstance(data.get("version"), str)
        and bool(data.get("version"))
    )


def wait_for_service_ready(host: str = "127.0.0.1", port: int = 8686, timeout: float = 15.0, interval: float = 0.2) -> bool:
    """Poll until our own panel answers /api/health, or the deadline passes.

    冷启动慢的机器上服务可能 1 秒还起不来：以前开窗线程只睡 1 秒就开
    --app 窗口，服务还没监听就打开一张连不上的空白页，而且开出来就
    一直空白、不会自动重试。先等就绪再开；15 秒还没好也返回 False，
    调用方照常开窗（和以前一样，用户刷新就能进），绝不因为等不到就
    让用户连窗口都没有。
    v37：默认间隔 0.5 秒→0.2 秒——沙箱实测服务在 350ms 后就绪时，
    0.5 秒间隔要 503ms 才检出，0.2 秒间隔约 400ms；每多 0.1 秒都是
    用户眼前的白屏时间。
    """
    deadline = time.monotonic() + timeout
    while True:
        if is_our_service_alive(host, port):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval)


# 启动页服务在面板就绪后多久自停（给页面留出跳转时间，见
# _SplashRequestHandler.do_GET 的 /splash-health 分支）。
_SPLASH_STOP_DELAY_SECONDS = 5.0


def _splash_page_html(panel_url: str) -> bytes:
    """Render the static splash page (v28).

    只写明“正在启动 + 明确状态行”，不依赖任何外部资源。页面用
    同源 fetch 轮询启动页服务自己的 /splash-health（服务在后台帮
    我们问面板 /api/health），通了就 location.replace 跳面板——
    启动页与面板不在同源，直接 fetch 面板会被 CORS 挡住，所以
    不直接问面板。panel_url 只进 JS 字符串（json.dumps 转义）。
    """
    panel_json = json.dumps(panel_url).replace("<", "\\u003c")
    page = (
        "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<title>简历猎手正在启动</title>"
        "<style>body{font-family:sans-serif;display:flex;min-height:100vh;"
        "margin:0;align-items:center;justify-content:center;background:#f4f6f8;"
        "color:#222}main{text-align:center}h1{font-size:20px;margin:0 0 12px}"
        "p{font-size:14px;color:#666;margin:0}</style></head><body><main>"
        "<h1>简历猎手正在启动，请稍等&hellip;</h1>"
        "<p id=\"status\">正在等本地服务起来&hellip;</p></main>"
        "<script>var panelUrl=" + panel_json + ";var started=Date.now();var fails=0;"
        "function showError(msg){document.getElementById('status').textContent=msg;}"
        "function tick(){"
        "fetch('/splash-health').then(function(r){return r.json()}).then(function(d){"
        "if(d.ready){location.replace(panelUrl);return}"
        # v29：服务明确死了（启动失败标记）就显示错误、不再无限轮询；
        # 联系不上启动页服务本身（进程已死）连续失败 10 次也一样，
        # 显示明确错误而不是一直转圈。
        "if(d.failed){showError(d.error||'本地服务启动失败，请重新双击「简历猎手」再试一次。');return}"
        # v30：超过 10 秒未就绪就显示已等秒数；没到 10 秒时显示服务端
        # 推来的当前阶段（清残留 / 启动服务…），用户能看到卡在哪一步。
        # v37：轮询 500ms→200ms 一轮，“已等秒数”按 Date.now() 实测
        # 经过时间算，不再按轮次数推算（换间隔后轮次不再等于秒数）。
        "if(Date.now()-started>10000){showError('启动有点慢，还在努力…（已等 '+Math.round((Date.now()-started)/1000)+' 秒）');}"
        "else if(d.stage){document.getElementById('status').textContent=d.stage;}"
        "setTimeout(tick,200)}).catch(function(){fails++;"
        "if(fails>=10){showError('本地服务没有响应，程序可能没有启动成功。请重新双击「简历猎手」再试一次；如果一直这样，请把 data/logs/jianli-lieshou.log 发给客服。');return}"
        "setTimeout(tick,200)})}"
        "tick();</script></body></html>"
    )
    return page.encode("utf-8")


class _SplashRequestHandler(http.server.BaseHTTPRequestHandler):
    """Serve the splash page + a same-origin readiness proxy (v28).

    只认两个路径：/（启动页）和 /splash-health（问面板好了没，
    后台用 is_our_service_alive 问面板 /api/health）。其余 404。
    protocol_version 用 HTTP/1.1 + 显式 Content-Length，避免 Chrome
    --app 里页面一直转圈。只在本机监听，见 start_splash_server。
    """

    panel_url = "http://127.0.0.1:8686"
    # 启动失败标记文件路径（v29）：/splash-health 读到它就向页面报
    # failed（见 do_GET），由 start_splash_server 填。
    failure_marker_path = None
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # 不往 stderr 刷请求日志
        pass

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self) -> None:
        try:
            path = urllib.parse.urlparse(self.path).path
            if path in ("/", "/index.html"):
                self._send(200, _splash_page_html(self.panel_url), "text/html; charset=utf-8")
            elif path == "/splash-health":
                parsed = urllib.parse.urlparse(self.panel_url)
                ready = is_our_service_alive(
                    parsed.hostname or "127.0.0.1",
                    parsed.port or 8686,
                    # v37：启动页每 200ms 轮询一轮，单次探针超时 1.0 秒
                    # 会积压重叠请求；本机回环 0.5 秒足够，不回包就当
                    # 这轮没好、下一轮再问，不死等。
                    timeout=0.5,
                )
                if ready and not getattr(self.server, "_splash_stop_scheduled", False):
                    # 服务好了：页面下次轮询就会跳面板；5 秒后自停，
                    # 给页面留出跳转时间——调用方不用抢着停（停早了
                    # 页面还在轮询，会卡在启动页跳不过去）。
                    self.server._splash_stop_scheduled = True
                    timer = threading.Timer(
                        _SPLASH_STOP_DELAY_SECONDS, stop_splash_server, args=(self.server,)
                    )
                    timer.daemon = True
                    timer.start()
                if ready:
                    self._send(200, json.dumps({"ready": True}).encode("utf-8"), "application/json")
                else:
                    # v29：服务没好、且启动失败标记已写（端口被占、
                    # 前端缺失等），直接告诉页面“明确死了”，页面
                    # 显示错误、不再无限轮询。
                    failed_error = None
                    marker_path = getattr(self, "failure_marker_path", None)
                    if marker_path is not None:
                        failed_error = read_startup_failure(marker_path)
                    if failed_error is not None:
                        self._send(
                            200,
                            json.dumps(
                                {"ready": False, "failed": True, "error": failed_error},
                                ensure_ascii=False,
                            ).encode("utf-8"),
                            "application/json",
                        )
                    else:
                        self._send(200, json.dumps({"ready": False, "stage": get_splash_stage()}, ensure_ascii=False).encode("utf-8"), "application/json")
            else:
                self._send(404, b"not found", "text/plain")
        except (BrokenPipeError, ConnectionResetError):
            pass

    do_HEAD = do_GET


def start_splash_server(panel_url: str, host: str = "127.0.0.1", failure_marker_path=None):
    """Start the lightweight splash server on a temp localhost port (v28).

    只用标准库 http.server，不引新依赖。返回 server（带 .splash_url
    属性），失败返回 None、永不抛异常。线程是 daemon：进程退出时
    不会拖住；正常流程由 run_server 在服务就绪后调 stop_splash_server
    干净停掉（见汇报里的 run_server 改动规格）。
    failure_marker_path（v29）：启动失败标记文件路径，/splash-health
    读到它就向页面报 failed。
    """
    try:
        handler = type(
            "SplashHandler",
            (_SplashRequestHandler,),
            {"panel_url": panel_url, "failure_marker_path": failure_marker_path},
        )
        server = http.server.ThreadingHTTPServer((host, 0), handler)
        server.daemon_threads = True
        server.splash_url = f"http://{host}:{server.server_address[1]}/"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server
    except Exception as exc:
        _logger.warning("start_splash_server: 启动页服务起不来：%s", exc)
        return None


def stop_splash_server(server) -> None:
    """Stop a splash server started by start_splash_server. Idempotent, never raises."""
    if server is None:
        return
    try:
        server.shutdown()
    except Exception:
        pass
    try:
        server.server_close()
    except Exception:
        pass


def find_app_browser(config: dict[str, Any] | None = None) -> str | None:
    """Return the selected browser executable path for --app mode, or None.

    走用户在“我的设置”里选的浏览器（自动 / Chrome / Edge / 手动路径，
    见 resolve_browser_executable）；所选浏览器找不到时按 Chrome→Edge
    回落，仍找不到返回 None，调用方降级走默认浏览器。v27 起主窗口
    与工作浏览器跑在同一个实例里（见模块 docstring），这里只决定
    用哪个可执行文件开 --app 窗口。
    """
    try:
        from bosshunter.browser.diagnostics import resolve_browser_executable

        return resolve_browser_executable(config).get("executable")
    except Exception:
        return None


def launch_app_window(
    url: str,
    config: dict[str, Any] | None = None,
    *,
    splash_url: str | None = None,
    panel_url: str | None = None,
) -> subprocess.Popen | None:
    """Open url in a standalone --app window; fall back to the default browser.

    v28 启动页：传了 splash_url 就先开启动页（窗口立刻出现），
    panel_url（默认就是 url）才是 watch_app_window_close 要盯的
    面板地址——_APP_WINDOW_URL 记面板地址，启动页地址另记
    _APP_WINDOW_SPLASH_URL。启动页自己会跳面板，标签页检测认
    得启动页标签（见 watch_app_window_close）。

    v27：--app 窗口与工作浏览器跑在同一个 Chrome 实例里——同一个
    专用配置目录（~/.jianli-lieshou/browser-profile）+ 同一个调试
    端口（pick_chrome_debug_port 的 pick：已在监听的端口优先复用，
    否则第一个空闲端口）。以前 --app 不带 --user-data-dir /
    --remote-debugging-port，走默认配置，是另一个进程：任务栏出现
    两个 Chrome 图标，主界面与工作浏览器登录态还不同步。
    v68：拆开了——面板跑自己的实例（专用目录 panel-profile +
    panel_ports 的端口，永远可见），工作浏览器跑另一个实例
    （browser-profile + chrome_ports，按开关静默/可见）。两个
    实例的登录态不再共享（面板本来也不需要 BOSS 登录态），工作
    浏览器的登录态仍在 browser-profile 里，模式切换重拉也不丢。
    这次新拉起的面板实例会记进 panel-browser state（v25 的退出
    清理按它停面板 Chrome）；端口已在监听时是交接给已在跑的实例，
    不记——那个实例不是这次拉的，Popen 的那个进程也立刻就退了。
    Returns the Popen handle when an --app window was launched (the exe
    holds it so the update path can close exactly this window later),
    or None when it fell back to webbrowser.open. Never raises: in any
    environment the user still reaches the panel.
    """
    global _APP_WINDOW_PROC
    global _APP_WINDOW_STARTED_AT
    global _APP_WINDOW_DEBUG_PORT
    global _APP_WINDOW_URL
    global _APP_WINDOW_SPLASH_URL
    executable = find_app_browser(config)
    if executable:
        # creationflags 只在 Windows 上传：CPython 在非 Windows 上收到
        # 非零 creationflags 直接抛 ValueError（之前无条件传，verify
        # 全量跑出 16 个失败，全是这一句）。
        kwargs: dict[str, Any] = {
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "stdin": subprocess.DEVNULL,
        }
        if os.name == "nt":
            kwargs["creationflags"] = _CREATE_NO_WINDOW
        # v68：面板用自己的 pick 与配置目录（见模块头注释）：端口已在
        # 监听说明面板实例已在跑，--app 交接给它；没在监听就由这次
        # 拉起的新实例占这个端口。任何一步失败都回落到不带 profile/
        # 端口的旧行为，总能开出窗口。
        debug_port: int | None = None
        profile_dir = None
        port_listening = False
        try:
            from bosshunter.browser.runtime import (
                _chrome_debug_version,
                get_panel_profile_dir,
                pick_panel_debug_port,
            )

            debug_port = pick_panel_debug_port(config)
            if debug_port is not None:
                profile_dir = get_panel_profile_dir()
                try:
                    profile_dir.mkdir(parents=True, exist_ok=True)
                except OSError:
                    profile_dir = None
                    debug_port = None
                else:
                    port_listening = _chrome_debug_version(debug_port) is not None
        except Exception:
            debug_port = None
            profile_dir = None
        args = [executable, f"--app={url}"]
        if splash_url is not None:
            # v28：先开启动页，窗口立刻出现；面板地址另记（watch 目标）。
            args = [executable, f"--app={splash_url}"]
        if debug_port is not None and profile_dir is not None:
            args = [
                executable,
                f"--user-data-dir={profile_dir}",
                f"--remote-debugging-port={debug_port}",
            ] + args[1:]
        # v33：--lang=zh-CN（见 _CHROME_UI_LANG_ARGS）：让这个专用实例
        # 的 Chrome 界面保持中文。v34 起 X 的 beforeunload 通用确认框
        # 已经去掉，这里只留语言作用。放哪里都行（Chrome 参数不认顺序），
        # 插在可执行文件后面、--app 之前，读起来顺。
        args = [args[0]] + _CHROME_UI_LANG_ARGS + _CHROME_NO_PROXY_ARGS + args[1:]
        # v32：窗口尺寸与位置记忆——按上次保存的几何（校验过）或默认
        # 几何给新窗口加 --window-size/--window-position；没有可用工作
        # 区信息（非 Windows）或没拿到几何时不加参数，走 Chrome 默认，
        # 不挡开窗。Chrome 把 --app 交给已在跑的实例时会忽略这两个
        # 参数（那个窗口已有自己的尺寸，关窗时由监视线程保存）。
        try:
            _geom_args = window_size_args(resolve_window_geometry())
        except Exception:
            _geom_args = []
        if _geom_args:
            args = args[:-1] + _geom_args + args[-1:]
        try:
            proc = subprocess.Popen(args, **kwargs)
        except OSError:
            proc = None
        if proc is not None:
            _APP_WINDOW_PROC = proc
            _APP_WINDOW_STARTED_AT = time.monotonic()
            _APP_WINDOW_DEBUG_PORT = debug_port
            _APP_WINDOW_URL = panel_url if panel_url is not None else url
            _APP_WINDOW_SPLASH_URL = splash_url
            if debug_port is not None and profile_dir is not None and not port_listening:
                # 这次新拉的面板实例：记进 panel-browser state，v25 的
                # 退出清理按它停面板 Chrome。交接的不记——那是已在跑
                # 实例的进程，不是这次拉的。
                try:
                    from bosshunter.browser.runtime import (
                        PANEL_STATE_FILENAME,
                        _record_launched_browser,
                    )

                    _record_launched_browser(
                        proc,
                        profile_dir,
                        debug_port,
                        executable,
                        state_filename=PANEL_STATE_FILENAME,
                    )
                except Exception:
                    pass
            return proc
    # 没找到 Edge/Chrome，或拉起失败：走默认浏览器，总能进界面。
    # v28：有启动页就开启动页（它自己会跳面板）。句柄没有，但
    # URL 还是记下来，watch 的状态与 --app 路径一致。
    _APP_WINDOW_URL = panel_url if panel_url is not None else url
    _APP_WINDOW_SPLASH_URL = splash_url
    import webbrowser

    webbrowser.open(splash_url if splash_url is not None else url)
    return None


def launch_splash_window(
    panel_url: str, config: dict[str, Any] | None = None
) -> tuple[subprocess.Popen | None, object | None]:
    """Start the splash server and open the --app window onto it (v28).

    返回 (proc, splash_server)：启动页服务在面板就绪后 5 秒自停，
    调用方不用抢着停；关窗退出时进程直接退出，服务随之消失。
    启动页服务起不来就直接开面板窗口（旧行为），不挡启动。
    永不抛异常。v29：连窗口都没拉起来（launch_app_window 抛异常）
    时记 last_splash_launch_failed()，调用方（run_server）要走
    可见报错、不要继续静默往下走。
    """
    global _LAST_SPLASH_LAUNCH_FAILED
    _LAST_SPLASH_LAUNCH_FAILED = False
    try:
        server = start_splash_server(panel_url, failure_marker_path=_SPLASH_FAILURE_MARKER_PATH)
    except Exception:
        server = None
    if server is None:
        return launch_app_window(panel_url, config), None
    try:
        proc = launch_app_window(
            panel_url, config, splash_url=server.splash_url, panel_url=panel_url
        )
    except Exception:
        # 窗口都没拉起来：启动页服务也没人看了，直接停掉。
        stop_splash_server(server)
        _LAST_SPLASH_LAUNCH_FAILED = True
        return None, None
    return proc, server


def close_app_window(timeout: float = 3.0) -> bool:
    """Terminate exactly the held --app window process, nothing else.

    Returns True when a live window process was terminated. v68：面板与
    工作浏览器已是两个实例，held 句柄是面板实例的主进程，terminate
    只关面板、不碰工作标签页（v27 共用实例时才会连工作标签一起关
    掉）。调用的地方是更新换版（apply_update 关窗后本来就要停
    runtime、停自己拉的 Chrome），不丢东西。Chrome 把 --app 交给
    已在跑实例时句柄早已退出，直接放过。关窗从不删浏览器配置。
    """
    global _APP_WINDOW_PROC
    global _APP_WINDOW_STARTED_AT
    global _APP_WINDOW_SPLASH_URL
    proc = _APP_WINDOW_PROC
    _APP_WINDOW_PROC = None
    _APP_WINDOW_STARTED_AT = None
    _APP_WINDOW_SPLASH_URL = None
    if proc is None or proc.poll() is not None:
        return False
    try:
        proc.terminate()
    except Exception:
        return False
    try:
        proc.wait(timeout=timeout)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    return True


def get_app_window_process() -> subprocess.Popen | None:
    """Return the held --app window handle (None when there is none)."""
    return _APP_WINDOW_PROC


def _list_debug_page_urls(port: int, timeout: float = 1.5) -> list[str] | None:
    """Return the URLs of page targets on a Chrome debug port, or None.

    None 表示端口没应答（浏览器没起、端口不是调试端口）——调用方
    绝不能把它读成“没有面板标签页”。返回的空列表才是真的“一个
    页面都没有”。永不抛异常。
    """
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/json/list", method="GET")
        with _open_local_url(req, timeout) as resp:
            data = json.load(resp)
    except Exception:
        return None
    if not isinstance(data, list):
        return None
    return [
        str(item.get("url") or "")
        for item in data
        if isinstance(item, dict) and item.get("type") == "page"
    ]


def wait_for_panel_tab(
    panel_url: str,
    debug_port: int | None,
    timeout: float = 10.0,
    interval: float = 0.2,
    splash_url: str | None = None,
    _list_tabs=None,
    _clock=None,
    _sleep=None,
) -> bool | None:
    """Poll a Chrome debug port until our panel (or splash) tab appears (v29).

    True：看到了面板/启动页标签页。False：调试端口应答、但 timeout
    内一直没看到我们的标签页——窗口没开出来（无窗口残留旧服务）。
    None：无法核实（没有调试端口，或端口一直没应答）——调用方
    绝不能把它读成“没有标签页”，只能按旧行为放行。永不抛异常。
    v37：默认间隔 0.5 秒→0.2 秒，与 server.py 里显式传的 0.2 一致，
    标签页出现后最多 0.2 秒就检出，不再多等半秒。
    """
    clock = _clock or time.monotonic
    sleep = _sleep or time.sleep
    if debug_port is None and _list_tabs is None:
        return None
    if _list_tabs is not None:
        list_tabs = _list_tabs
    else:
        list_tabs = lambda: _list_debug_page_urls(debug_port)  # noqa: E731
    ever_answered = False
    deadline = clock() + timeout
    while True:
        try:
            urls = list_tabs()
        except Exception:
            urls = None
        if urls is not None:
            ever_answered = True
            for url in urls:
                if url.startswith(panel_url) or (splash_url and url.startswith(splash_url)):
                    return True
        if clock() >= deadline:
            return False if ever_answered else None
        sleep(interval)


def watch_app_window_close(
    on_close,
    grace_seconds: float = 5.0,
    poll_interval: float = 0.5,
    wait_for_proc_seconds: float = 30.0,
    _get_proc=None,
    _started_at: float | None = None,
    _is_update_applying=None,
    _clock=None,
    _sleep=None,
    _panel_url: str | None = None,
    _debug_port: int | None = None,
    _list_tabs=None,
    _tab_watch_seconds: float = 60.0,
    _splash_url: str | None = None,
    _service_alive=None,
    _get_window_bounds=None,
    _save_geometry=None,
    _geometry_save_interval: float = _GEOMETRY_SAVE_INTERVAL_SECONDS,
) -> bool:
    """Watch the held --app window; call on_close() once the user closes it.

    run_server 在守护线程里跑这个函数。语义（v25，v27 补了标签页信号，
    v29 收紧了退出条件）：
    - 先等 _APP_WINDOW_PROC 出现（开窗是异步线程做的），等不到就
      返回 False、不做任何事；
    - 句柄在 grace_seconds（默认 5 秒）内就退出，视为 Chrome 把
      --app 交给了已在跑的实例的假退出：没有标签页检测就直接返回
      False（旧行为）；有检测就改看标签页，面板标签页在已在跑的
      实例里——60 秒内一直没看到面板标签页也放弃，返回 False；
    - 句柄活过 grace 后才退出，视为用户关窗，调一次 on_close()、
      返回 True——但 v29 起还要同时满足：服务应答过 /api/health，
      且（有标签页观测时）面板标签页确实出现过；启动中途死掉的
      进程绝不能靠一个关窗信号就把自己退掉；
    - 句柄还活着但面板标签页已经出现过、现在又没了，也视为关窗：
      带调试端口的 Chrome 关掉最后一个窗口后进程可能还留着，只看
      句柄就看不到这次关窗；端口没应答时不判（那不是“标签页没了”，
      只是暂时问不到）；v29 起同样要求服务应答过 /api/health，
      标签页从未出现过时绝不调 on_close；
    - 更新进行中（updater._UPDATE_APPLYING 置位，apply_update 自己
      会关窗、停 runtime、起 bat）绝不抢跑：直接返回 False。
    _service_alive（测试注入）：无参可调用，返回服务是否应答过
    /api/health；默认按面板地址实时问 /api/health。on_close 里抛
    异常只记日志、不让监视线程崩掉。永不抛异常。
    _get_window_bounds/_save_geometry/_geometry_save_interval（v32，
    测试注入）：窗口外框查询/保存/保存间隔；默认每 5 秒问一次当前
    --app 窗口外框、变了才写盘（关窗那一刻窗口已没，事后问不到，
    只能靠生前定期保存）。
    """
    clock = _clock or time.monotonic
    sleep = _sleep or time.sleep
    get_proc = _get_proc or get_app_window_process
    if _is_update_applying is None:
        try:
            from bosshunter.updater import is_update_applying as _is_update_applying
        except Exception:
            _is_update_applying = lambda: False  # noqa: E731
    try:
        deadline = clock() + wait_for_proc_seconds
        proc = None
        while clock() < deadline:
            proc = get_proc()
            if proc is not None:
                break
            sleep(poll_interval)
        if proc is None:
            return False
        started_at = _started_at if _started_at is not None else _APP_WINDOW_STARTED_AT
        if started_at is None:
            # 句柄有了、启动时间没记上（不应发生）：从第一次看到句柄
            # 起算，宁可漏一次真关窗也不误杀刚交接的假退出。
            started_at = clock()
        panel_url = _panel_url if _panel_url is not None else _APP_WINDOW_URL
        splash_url = _splash_url if _splash_url is not None else _APP_WINDOW_SPLASH_URL
        debug_port = _debug_port if _debug_port is not None else _APP_WINDOW_DEBUG_PORT
        if _list_tabs is not None:
            list_tabs = _list_tabs
        elif panel_url is not None and debug_port is not None:
            list_tabs = lambda: _list_debug_page_urls(debug_port)  # noqa: E731
        else:
            list_tabs = None
        # v29：服务是否应答过 /api/health（sticky，一旦见过就一直算见过）。
        # 默认按面板地址实时问；测试经 _service_alive 注入。
        if _service_alive is not None:
            service_alive = _service_alive
        elif panel_url:
            _parsed = urllib.parse.urlparse(panel_url)
            _host = _parsed.hostname or "127.0.0.1"
            _port = _parsed.port or 8686
            service_alive = lambda: is_our_service_alive(_host, _port, timeout=1.0)  # noqa: E731
        else:
            service_alive = None
        seen_panel = False
        seen_healthy = False

        # v32：窗口尺寸与位置记忆的保存端。关窗那一刻窗口已经没了，
        # 事后问不到尺寸，只能靠监视循环里定期记（默认每 5 秒问一次
        # 当前窗口外框，变了才写盘；崩溃也最多丢一个间隔内的最后一次
        # 调整）。几何路径没配好时不问不存；_get_window_bounds /
        # _save_geometry 只给测试注入。失败一律静默，绝不影响关窗监视。
        if _save_geometry is not None:
            _geometry_saver = _save_geometry
        elif get_window_geometry_path() is not None:
            _geometry_saver = lambda bounds: save_window_geometry(  # noqa: E731
                get_window_geometry_path(),
                {"x": bounds[0], "y": bounds[1], "width": bounds[2], "height": bounds[3]},
            )
        else:
            _geometry_saver = None
        _geometry_query = _get_window_bounds or _query_app_window_bounds
        _last_geometry_save_at: float | None = None
        _last_saved_bounds = None

        def _fire(require_tab: bool) -> bool:
            # v29 铁律：只在“标签页确实出现过、后来又消失、且服务
            # 应答过 /api/health”时退出；句柄路径（看不到标签页）
            # 同样要求服务应答过。任一条件不满足都不是真关窗，
            # 直接返回 False、不退出进程。
            if require_tab and not seen_panel:
                return False
            if not seen_healthy:
                return False
            try:
                on_close()
            except Exception as exc:
                _logger.warning("watch_app_window_close: on_close 失败：%s", exc)
            return True

        tab_only = False
        tab_only_deadline: float | None = None
        while True:
            try:
                if _is_update_applying():
                    return False
            except Exception:
                pass
            if service_alive is not None and not seen_healthy:
                try:
                    if service_alive():
                        seen_healthy = True
                except Exception:
                    pass
            if not tab_only:
                try:
                    exited = proc.poll() is not None
                except Exception:
                    return False
                if exited:
                    if clock() - started_at >= grace_seconds:
                        # 句柄活过 grace 才退出：有标签页观测时还要求
                        # 标签页出现过；无论如何都要求服务应答过。
                        if _fire(require_tab=list_tabs is not None):
                            return True
                        return False
                    # grace 内的假退出：交接给已在跑实例。没检测就返回；
                    # 有检测就改看标签页，60 秒没看到面板标签页也放弃。
                    # 一旦进了 tab-only 就不再回头看句柄——否则同一个
                    # 已退的句柄在 5 秒后会被重算成“活过 grace 的真关窗”。
                    if list_tabs is None:
                        return False
                    tab_only = True
                    tab_only_deadline = clock() + _tab_watch_seconds
            if list_tabs is not None:
                if tab_only and not seen_panel and tab_only_deadline is not None and clock() >= tab_only_deadline:
                    return False
                try:
                    urls = list_tabs()
                except Exception:
                    urls = None
                if urls is not None:
                    # v28：启动页标签也算“我们的标签页”——启动页阶段
                    # 关窗是真关窗，不是交接假退出：启动页出现过、后
                    # 来没了，就触发 on_close（tab-only 路径下 grace
                    # 内退出的句柄也不会把它吞掉）。
                    def _is_our_tab(url: str) -> bool:
                        if panel_url and url.startswith(panel_url):
                            return True
                        return bool(splash_url and url.startswith(splash_url))

                    if any(_is_our_tab(url) for url in urls):
                        seen_panel = True
                    elif seen_panel:
                        # v29：标签页没了、但服务从未应答过 /api/health
                        # （启动中途死掉）时不退出——那不是用户关窗，
                        # 是启动失败的残留信号。
                        if _fire(require_tab=True):
                            return True
                        return False
            # v32：定期记一次当前窗口尺寸/位置（见上面 _geometry_saver
            # 的注释）。窗口已关时问不到，返回 None 就跳过，不写盘。
            if _geometry_saver is not None:
                _now = clock()
                if (
                    _last_geometry_save_at is None
                    or _now - _last_geometry_save_at >= _geometry_save_interval
                ):
                    _last_geometry_save_at = _now
                    try:
                        _bounds = _geometry_query()
                    except Exception:
                        _bounds = None
                    if _bounds is not None and _bounds != _last_saved_bounds:
                        try:
                            if _geometry_saver(_bounds):
                                _last_saved_bounds = _bounds
                        except Exception:
                            pass
            sleep(poll_interval)
    except Exception as exc:
        _logger.warning("watch_app_window_close: 监视失败：%s", exc)
        return False
