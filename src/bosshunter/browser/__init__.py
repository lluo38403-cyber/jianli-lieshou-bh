"""Browser facade backed by BossHunter's built-in Browser Runtime."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from bosshunter.browser.client import RuntimeClient
from bosshunter.browser.runtime import (
    ensure_runtime,
    get_runtime_url,
    get_work_browser_status,
    pick_chrome_debug_port,
    runtime_health,
    runtime_targets,
    set_browser_config,
    set_desired_headless,
    task_browser_gone,
)

_logger = logging.getLogger(__name__)

CDP_PROXY_URL = get_runtime_url()
CDP_DIRECT_URL = "http://localhost:9222"
CDP_DEFAULT_URL = "http://127.0.0.1:9222"
NAV_TIMEOUT_MS = 15000

# v68：开关 = 浏览器运行模式，唯一事实来源是这个进程内全局——
# 开 = 可见浏览器窗口，关 = 后台静默无窗口（--headless=new）。
# 每次决定显隐/模式都现读它，不拍快照；服务器收到设置保存、值变了
# 就立刻按新值重拉浏览器（无任务时）或记下来等任务结束再重拉
# （任务跑着时），见 request_browser_mode。登录与任务浏览器共用
# 同一份用户数据目录，模式切换重拉也不丢登录态。
_SHOW_BROWSER_OVERRIDE = False
# 验证码等待期间：用户必须亲眼看到验证页才能手动过，显隐逻辑暂停
# （守望线程不最小化、开关切换也不碰窗口），验证完自动解除。
_VERIFICATION_HOLD = False


def set_show_browser(value: bool) -> None:
    """Set the live show-browser override (v68: 开=可见，关=静默无窗口）。

    同时写 runtime 的期望模式：下次拉浏览器按这个模式起。
    """
    global _SHOW_BROWSER_OVERRIDE
    _SHOW_BROWSER_OVERRIDE = bool(value)
    set_desired_headless(not _SHOW_BROWSER_OVERRIDE)


def get_show_browser() -> bool:
    """Current show-browser override (v68：开=可见，关=静默无窗口）。"""
    return _SHOW_BROWSER_OVERRIDE


def get_browser_mode() -> str:
    """Live work-browser mode for the panel: "silent" or "visible" (v68).

    有我们实例在跑时以实例为准；没在跑时以开关（目标模式）为准——
    面板显示的是“当前模式”，不是配置值。
    """
    status = get_work_browser_status()
    if status["running"]:
        return "silent" if status["headless"] else "visible"
    return "visible" if get_show_browser() else "silent"


def browser_is_headless() -> bool:
    """True only when our work browser is live and headless (v68)."""
    status = get_work_browser_status()
    return bool(status["running"] and status["headless"])


def _relaunch_work_browser(*, headless: bool) -> bool:
    """(Re)launch the work browser in the given mode; True when it answers.

    模式已经对时 launch 自己会复用，不动；不对时停掉重拉（同一配置
    目录，登录态不丢）。没拉起过时直接拉。
    """
    return ensure_runtime(headless=headless)


def request_browser_mode(show: bool, *, defer: bool = False) -> dict[str, Any]:
    """Switch the work-browser mode (v68).

    show=True → 可见浏览器窗口；False → 后台静默无窗口。无任务时
    立刻重拉生效（同一配置目录，登录态不丢）；任务跑着时
    （defer=True）只记下目标模式，任务结束时
    apply_pending_browser_mode() 再重拉。验证码等待期间不切换——
    用户必须看到验证页。没在跑的浏览器：切可见就现拉一个出来
    （让用户立刻看到切换生效），切静默则什么都不做（没窗口可藏，
    下次启动按静默起）。
    """
    set_show_browser(show)
    mode = "visible" if show else "silent"
    if verification_hold_active():
        return {
            "applied": False,
            "deferred": True,
            "mode": mode,
            "message": "正在等你手动验证，验证完再切换。",
        }
    if defer:
        return {
            "applied": False,
            "deferred": True,
            "mode": mode,
            "message": "已记下，本轮任务结束后切换。",
        }
    status = get_work_browser_status()
    if not status["running"] and not show:
        return {"applied": True, "deferred": False, "mode": mode, "message": "已切换到后台静默模式。"}
    if not _relaunch_work_browser(headless=not show):
        return {
            "applied": False,
            "deferred": False,
            "mode": mode,
            "message": "浏览器没连上：工作浏览器没启动起来，再试一次。",
        }
    return {
        "applied": True,
        "deferred": False,
        "mode": mode,
        "message": "已切换到可见浏览器模式。" if show else "已切换到后台静默模式。",
    }


def apply_pending_browser_mode(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Apply the desired mode after a task ends (v68).

    任务跑着时拨的开关只改了目标模式没重拉；任务结束调这里，模式
    不一致就重拉一次（无任务时立即生效）。没有待应用的切换时不动。
    传 config 时以配置里的开关值为准（事实来源）——验证码重拉后
    进程内开关还留在“开”，任务结束要按配置切回静默，不能按进程
    内开关值判断。
    """
    if isinstance(config, dict):
        set_show_browser(bool((config.get("ui") or {}).get("show_delivery_browser", False)))
    mode = get_browser_mode()
    if verification_hold_active():
        return {
            "applied": False,
            "deferred": True,
            "mode": mode,
            "message": "正在等你手动验证，验证完再切换。",
        }
    status = get_work_browser_status()
    want_headless = not get_show_browser()
    if not status["running"]:
        return {"applied": True, "deferred": False, "mode": mode, "message": ""}
    if status["headless"] == want_headless:
        return {"applied": True, "deferred": False, "mode": mode, "message": ""}
    ok = _relaunch_work_browser(headless=want_headless)
    return {
        "applied": ok,
        "deferred": False,
        "mode": get_browser_mode(),
        "message": "" if ok else "浏览器没连上：工作浏览器没启动起来，再试一次。",
    }


def ensure_browser_mode_for_task(config: dict[str, Any] | None = None) -> bool:
    """Make sure the work browser runs in the mode the config asks (v68).

    任务开始时调：上次“去登录”强制可见后浏览器还留在可见模式，
    而配置要求静默时，在这里重拉回静默（同一配置目录，登录态不丢），
    任务全程不弹窗。模式已经对就什么都不做。返回 False 表示浏览器
    没能按要的模式起来（调用方按“浏览器没连上”处理）。
    """
    if isinstance(config, dict):
        show = bool((config.get("ui") or {}).get("show_delivery_browser", False))
    else:
        show = get_show_browser()
    set_show_browser(show)
    status = get_work_browser_status()
    if not status["running"]:
        return True  # 没在跑：启动时按模式拉，_ready 那边会处理。
    if status["headless"] == (not show):
        return True
    return _relaunch_work_browser(headless=not show)


def set_verification_hold(value: bool) -> None:
    """Mark/unmark a manual-verification wait (v59 图3）。"""
    global _VERIFICATION_HOLD
    _VERIFICATION_HOLD = bool(value)


def verification_hold_active() -> bool:
    """True while a manual-verification wait is in progress (v59 图3）。"""
    return _VERIFICATION_HOLD


def configure(config: dict[str, Any] | None = None) -> None:
    """Set process-wide browser configuration used by runtime helpers."""
    set_browser_config(config)


def _client() -> RuntimeClient:
    return RuntimeClient()


def _ready(allow_launch: bool = True, target_url: str | None = None, headless: bool | None = None) -> bool:
    from bosshunter.browser.ownership import browser_execution
    with browser_execution():
        return ensure_runtime(allow_launch=allow_launch, target_url=target_url, headless=headless)


def check_chrome_connection() -> dict | None:
    """Check whether Browser Runtime can connect to Chrome."""
    if not _ready():
        return None
    return _client().health()


def get_page_targets(headless: bool | None = None) -> list[dict]:
    """Get page targets from Browser Runtime.

    headless：本次要的浏览器模式（None=按开关现算）。去登录强制可见
    时传 False——open_platform_tab 已经把浏览器切成可见了，后续的
    targets 复核绝不能再按开关把它切回静默（v69 run5/T3 实测：复核
    里的 _ready() 没传模式，刚切好的可见实例立刻被切回无头）。
    """
    if not _ready(headless=headless):
        return []
    return _client().targets()


def find_boss_tab() -> dict | None:
    """Find a BOSS直聘 tab in Chrome."""
    for target in get_page_targets():
        if "zhipin.com" in target.get("url", ""):
            return target
    return None


def find_zhilian_tab() -> dict | None:
    """Find a 智联招聘 tab in Chrome without opening or logging in."""
    for target in get_page_targets():
        url = str(target.get("url", ""))
        if "zhaopin.com" in url:
            return target
    return None


def find_51job_tab() -> dict | None:
    """Find a 前程无忧 51job tab in Chrome without opening or logging in."""
    for target in get_page_targets():
        url = str(target.get("url", ""))
        if "51job.com" in url:
            return target
    return None


def find_liepin_tab() -> dict | None:
    """Find a 猎聘 tab in Chrome without opening or logging in."""
    for target in get_page_targets():
        url = str(target.get("url", ""))
        if "liepin.com" in url:
            return target
    return None


def new_tab(url: str, background: bool = True, *, honor_show_browser: bool = True) -> str | None:
    """Open a tab and return its target ID.

    v54：默认后台打开——投递/采集/监测的标签都不该抢前台；只有用户
    主动点的“去登录”才显式传 background=False。以前默认 False，
    任何一个漏传的调用点都会前台建标签、闪用户一下。
    v59 图3：开关开了，自动化新标签也按前台开——用户开开关就是
    要看着过程，后台建标签他看不见。PDF 渲染（简历导出）与开关无
    关，调用方传 honor_show_browser=False 保持后台。
    """
    if honor_show_browser and get_show_browser():
        background = False
    if not _ready(target_url=url):
        return None
    return _client().new_tab(url, background=background)


def minimize_work_browser() -> None:
    """把工作浏览器所有窗口最小化（v57 图2/图3）。

    任务开始、开关关闭时调用：工作窗口可能上轮还留在前台，先压回
    后台再开工。只读已启动的 runtime，浏览器没起来就不拉起——免得
    为了最小化反而把浏览器拉出来闪一下。面板窗口（127.0.0.1:8686）
    不是工作窗口，不碰。验证码等待期间不碰——用户必须看到验证页。
    v68：静默无窗口模式下没有窗口可管，直接返回（最小化一个不存在
    的窗口没有意义）。
    """
    if browser_is_headless():
        return
    if verification_hold_active():
        return
    try:
        targets = runtime_targets() or []
    except Exception:
        return
    for target in targets:
        url = str(target.get("url") or "")
        if "127.0.0.1:8686" in url:
            continue
        target_id = target.get("targetId") or target.get("id")
        if not target_id:
            continue
        try:
            _client().minimize(str(target_id))
        except Exception:
            continue


def close_work_tabs() -> int:
    """Close all work tabs, keeping the panel window alive (v61).

    任务结束时调：只关工作标签（BOSS/智联/51job/猎聘页、data: 起始
    页），本机回环标签（面板 127.0.0.1:8686、启动页）一个不动——
    v68 起面板与工作浏览器已是两个实例，杀工作浏览器进程也不会
    关掉面板；但进程要留着：后台巡检要靠它查登录态、下个任务启动
    也快，所以只关标签不杀进程。验证码等待期间不碰——用户必须看到
    验证页。只读已启动的 runtime，浏览器没起来就不拉起；直接调
    RuntimeClient，不走 _ready()，免得为了关标签反而把浏览器拉出来。
    静默模式下同样关标签（无窗口实例里的标签也要清干净）。
    """
    if verification_hold_active():
        return 0
    try:
        targets = runtime_targets() or []
    except Exception:
        return 0
    closed = 0
    for target in targets:
        url = str(target.get("url") or "")
        if "127.0.0.1" in url:
            continue
        target_id = target.get("targetId") or target.get("id")
        if not target_id:
            continue
        try:
            if _client().close_tab(str(target_id)):
                closed += 1
        except Exception:
            continue
    return closed


def apply_browser_visibility(target_id: str) -> None:
    """按开关现值决定这个标签的显隐（v59 图3）。

    开关开就置前，关就最小化；每次调用都现读开关，不拍快照——
    开关中途切换，下一处显隐决策立刻按新值走。验证码等待期间不
    碰窗口（用户必须看到验证页），激活/最小化失败都静默忽略。
    v68：静默无窗口模式下没有窗口可管，直接返回。
    """
    if browser_is_headless():
        return
    if verification_hold_active():
        return
    try:
        if get_show_browser():
            _client().activate(target_id)
        else:
            _client().minimize(target_id)
    except Exception:
        pass


def activate_work_browser() -> None:
    """开关打开时把工作浏览器窗口置前（v59 图3）。

    只置前第一个工作窗口——够用户看着过程；逐个窗口都置前只会
    闪屏。只读已启动的 runtime，浏览器没起来就不拉起。面板窗口
    （127.0.0.1:8686）不是工作窗口，不碰。v68：静默无窗口模式下
    没有窗口可置前，直接返回（切可见请走 request_browser_mode）。
    """
    if browser_is_headless():
        return
    try:
        targets = runtime_targets() or []
    except Exception:
        return
    for target in targets:
        url = str(target.get("url") or "")
        if "127.0.0.1:8686" in url:
            continue
        target_id = target.get("targetId") or target.get("id")
        if not target_id:
            continue
        try:
            _client().activate(str(target_id))
        except Exception:
            pass
        return


def minimize_tab(target_id: str) -> bool:
    """Minimize the window holding this tab (v54: site-opened tabs)."""
    if not _ready():
        return False
    return _client().minimize(target_id)


def activate_tab(target_id: str, headless: bool | None = None) -> bool:
    """Bring a tab (and its window) to the front.

    headless：同 get_page_targets——去登录传 False，免得切前台时又
    把刚切好的可见浏览器按开关切回静默。
    """
    if not _ready(headless=headless):
        return False
    return _client().activate(target_id)


def _same_site_host(left: str, right: str) -> bool:
    """True when two URLs belong to the same site (last two host labels).

    Good enough for the four platforms (all *.com); not a general
    public-suffix check, and it never needs to be one here.
    """
    left_host = (urlparse(left).hostname or "").lower()
    right_host = (urlparse(right).hostname or "").lower()
    if not left_host or not right_host:
        return False
    left_parts = left_host.split(".")
    right_parts = right_host.split(".")
    return left_parts[-2:] == right_parts[-2:]


def _normalize_url(url: str) -> str:
    return url.rstrip("/") or "/"


def _chrome_port_check() -> dict[str, Any]:
    """Compare the Chrome port the runtime actually connected to with the expected one.

    打开成功后核对一次落点：runtime_health() 上报的 chromePort 与
    pick_chrome_debug_port() 的期望端口不一致，说明代理连上的不是
    工作浏览器（例如个人 Chrome 抢在了前面），登录页可能落在另一个
    窗口。只做核对、不拦、不回退：调用方据 port_mismatch 决定是否提醒。
    任一端口拿不到时无法比对，按一致处理（port_mismatch=False）。
    """
    try:
        health = runtime_health()
        actual = health.get("chromePort") if isinstance(health, dict) else None
        expected = pick_chrome_debug_port()
        actual_port = int(actual) if actual is not None else None
        mismatch = actual_port is not None and expected is not None and actual_port != expected
        if mismatch:
            _logger.warning(
                "去登录落点与期望不一致：代理实际连的 Chrome 端口是 %s，期望端口是 %s",
                actual_port,
                expected,
            )
        return {"port_mismatch": mismatch, "chrome_port": actual_port}
    except Exception as exc:
        _logger.warning("去登录落点校验失败：%s", exc)
        return {"port_mismatch": False, "chrome_port": None}


def _verify_tab_visible(target_id: str, attempts: int = 3, delay: float = 0.3, headless: bool | None = None) -> bool:
    """Confirm the tab shows up in the runtime's fresh target list.

    headless：同 get_page_targets——去登录传 False，复核不能把刚切
    好的可见浏览器按开关切回静默（v69 run5/T3 实测教训）。

    v55 图1：去登录以前只凭 Target.createTarget 的返回值就报成功——
    代理一旦连的是另一个 Chrome 实例（浏览器重启、端口被别的实例
    占了），标签页落在别的浏览器里，检测这边永远看不到，用户登上
    了程序还说“还没查过”。打开后立刻用检测同一路的 targets 列表
    复核一次，3 次都看不到才算没落到工作浏览器。
    """
    for _ in range(attempts):
        try:
            targets = get_page_targets(headless=headless)
        except Exception:
            targets = []
        if any(str(target.get("targetId") or "") == target_id for target in targets if isinstance(target, dict)):
            return True
        time.sleep(delay)
    return False


def open_platform_tab(url: str) -> dict[str, Any]:
    """Open a platform page in the work browser, reusing its tab if open.

    v27：登录按钮点一次就该有明确结果。已打开对应标签页时切过去
    （登录页本身或站点首页：直接置前；不是目标页时先导航过去），
    不再新开一个；没打开才新开。browser_started 表示这次调用之前
    浏览器还没起来、是这次现拉的——前端据此给“工作浏览器已启动”
    的反馈，而不是含糊的“已打开”。
    只在“去登录”用：采集/投递的 new_tab 语义不变（永远新开）。
    成功返回里带 port_mismatch / chrome_port（见 _chrome_port_check）：
    代理实际连的 Chrome 端口与期望端口不一致时前端可据此提醒用户。
    v55：成功还要带 verified=True——新开/复用的标签页必须在检测
    同一路的 targets 列表里复核到，否则这次打开不算成功（标签页
    落在了别的浏览器里），前端不启动登录守望、直接报原因。
    失败时仍只报“浏览器没连上…”，不加回退。
    v68：去登录强制可见——_ready 传 headless=False，静默模式下会
    先把工作浏览器重拉成可见窗口（同一配置目录，登录态不丢）。
    任务跑着时点“去登录”，重拉会让当前任务干净停下（v61 前例：
    浏览器没了任务就停），登录本身不受影响。
    """
    was_up = runtime_targets() is not None
    if not _ready(target_url=url, headless=False):
        return {
            "target_id": None,
            "browser_started": False,
            "reused_tab": False,
            "message": "浏览器没连上：工作浏览器没启动起来，再点一次试试。",
        }
    for target in get_page_targets(headless=False):
        target_url = str(target.get("url") or "")
        target_id = str(target.get("targetId") or "")
        if not target_id or not _same_site_host(target_url, url):
            continue
        # 只复用“已经是目标页”或“站点首页”的标签页：别的页面（岗位
        # 列表、详情页）可能是用户正在看的东西，不抢过来导航走。
        target_path = urlparse(target_url).path or "/"
        if _normalize_url(target_url) != _normalize_url(url) and target_path not in ("", "/"):
            continue
        if _normalize_url(target_url) != _normalize_url(url):
            navigate(target_id, url, headless=False)
        activate_tab(target_id, headless=False)
        if not _verify_tab_visible(target_id, headless=False):
            return {
                "target_id": None,
                "browser_started": not was_up,
                "reused_tab": True,
                "verified": False,
                "message": "登录页没开在工作浏览器里：在浏览器里没看到这个标签页，再点一次试试。",
                **_chrome_port_check(),
            }
        return {
            "target_id": target_id,
            "browser_started": not was_up,
            "reused_tab": True,
            "verified": True,
            "message": "已经打开了，直接切过去了。",
            **_chrome_port_check(),
        }
    # 去登录必须前台：用户要亲眼看见登录页、亲手登录，所以这里显式
    # 传 background=False（v54 起 new_tab 默认后台，不写就错了）。
    target_id = _client().new_tab(url, background=False)
    if not target_id:
        return {
            "target_id": None,
            "browser_started": not was_up,
            "reused_tab": False,
            "verified": False,
            "message": "浏览器没连上：工作浏览器没启动起来，再点一次试试。",
        }
    if not _verify_tab_visible(target_id, headless=False):
        return {
            "target_id": None,
            "browser_started": not was_up,
            "reused_tab": False,
            "verified": False,
            "message": "登录页没开在工作浏览器里：在浏览器里没看到这个标签页，再点一次试试。",
            **_chrome_port_check(),
        }
    return {
        "target_id": target_id,
        "browser_started": not was_up,
        "reused_tab": False,
        "verified": True,
        "message": "已在工作浏览器打开。",
        **_chrome_port_check(),
    }


def close_tab(target_id: str) -> bool:
    """Close a tab by target ID."""
    if not _ready():
        return False
    return _client().close_tab(target_id)


def navigate(target_id: str, url: str, headless: bool | None = None) -> bool:
    """Navigate a tab to a URL.

    headless：同 get_page_targets——去登录传 False，免得导航时又把
    刚切好的可见浏览器按开关切回静默。
    """
    if not _ready(headless=headless):
        return False
    return _client().navigate(target_id, url)


def evaluate(target_id: str, expression: str, timeout: float = 30) -> Any:
    """Execute JavaScript in a tab and return the runtime value."""
    if not _ready():
        return None
    return _client().evaluate(target_id, expression, timeout)


def click(target_id: str, selector: str) -> bool:
    """Click an element by CSS selector using DOM click."""
    if not _ready():
        return False
    return _client().click(target_id, selector)


def click_at(target_id: str, selector_or_xy: str) -> bool:
    """Click by selector or x,y coordinates using CDP mouse events."""
    if not _ready():
        return False
    return _client().click_at(target_id, selector_or_xy)


def type_text(target_id: str, text: str, human: bool = False) -> bool:
    """Insert text using CDP input events."""
    if not _ready():
        return False
    return _client().type_text(target_id, text, human=human)


def press_key(target_id: str, key: str) -> bool:
    """Press a supported browser key using CDP keyboard events."""
    if not _ready():
        return False
    return _client().press_key(target_id, key)


def set_files(target_id: str, selector: str, files: list[str]) -> bool:
    """Set files on a file input."""
    if not _ready():
        return False
    return _client().set_files(target_id, selector, files)


def scroll(target_id: str, y: int = 0, direction: str = "") -> bool:
    """Scroll a page."""
    if not _ready():
        return False
    return _client().scroll(target_id, y=y, direction=direction)


def screenshot(target_id: str, file_path: str | Path, *, selector: str = "") -> bool:
    """Capture a screenshot to a file."""
    if not _ready():
        return False
    return _client().screenshot(target_id, file_path, selector=selector)


def print_pdf(target_id: str, file_path: str | Path) -> bool:
    """Render a target as PDF to a file."""
    if not _ready():
        return False
    return _client().print_pdf(target_id, file_path)


def get_page_info(target_id: str) -> dict | None:
    """Get page title, URL, and ready state."""
    if not _ready():
        return None
    return _client().info(target_id)


def wait_for_load(target_id: str, timeout: float = 10.0, stop_event=None) -> bool:
    """Wait for page ready state to become complete.

    Returns False on timeout or when ``stop_event`` is set. Callers must
    check the stop event after a False return instead of treating it as a
    page-load failure to retry: a stop interrupt is a normal interrupt,
    not a load failure.
    """
    start = time.time()
    while time.time() - start < timeout:
        if stop_event is not None and stop_event.is_set():
            return False
        info = get_page_info(target_id)
        if info and info.get("ready") == "complete":
            return True
        if stop_event is not None:
            # 收到停止立即中断：不等满 0.5 秒轮询间隔。
            if stop_event.wait(0.5):
                return False
        else:
            time.sleep(0.5)
    return False
