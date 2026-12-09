"""Workbench background task runner."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from threading import Event, Lock, Thread, Timer
from typing import Any, Callable
from uuid import uuid4

from bosshunter.browser import (
	activate_work_browser,
	apply_pending_browser_mode,
	ensure_browser_mode_for_task,
	get_show_browser,
	close_work_tabs,
	minimize_work_browser,
)
from bosshunter.browser.runtime import set_task_browser_no_relaunch
from bosshunter.browser.ownership import browser_execution
from bosshunter.user_errors import format_user_error, sanitize_user_log_line
from contextlib import nullcontext
from copy import deepcopy


logger = logging.getLogger(__name__)


def _apply_startup_browser_visibility() -> None:
	"""任务启动 0.5 秒后按开关现值显/隐工作浏览器（v59 图3）。

	开关开就置前、关就压回后台；只给真的会碰浏览器的任务安排。
	"""
	if get_show_browser():
		activate_work_browser()
	else:
		minimize_work_browser()


MODE_LABELS = {
    "full": "运行全流程",
    "collect": "单独采集",
    "score": "单独 AI 评分",
    "rescore": "重新评分",
    "greet": "生成招呼语",
    "monitor": "单独监测",
    "deliver": "确认投递",
}

TERMINAL_STATUSES = {"completed", "failed", "stopped"}
ACTIVE_STATUSES = {"running", "stopping", "paused"}
DEADLINE_MODES = {"full", "monitor", "deliver"}


class TaskAlreadyRunningError(RuntimeError):
    """Raised when a mutually exclusive workbench task is already active."""


@dataclass
class WorkbenchTask:
    id: str
    mode: str
    label: str
    status: str = "running"
    logs: list[str] = field(default_factory=list)
    error: str | None = None
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    updated_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    deadline_at: str | None = None
    stop_reason: str | None = None
    stop_requested: Event = field(default_factory=Event, repr=False)
    pause_requested: Event = field(default_factory=Event, repr=False)
    # v54 图10：跳过当前等待——只置事件，不停任务；等待循环看到就提前
    # 结束当前等待、继续投下一个岗位。
    wait_skip_requested: Event = field(default_factory=Event, repr=False)
    metrics: dict[str, int] = field(default_factory=dict)
    progress: dict[str, Any] = field(default_factory=dict)
    context: dict[str, Any] = field(default_factory=dict, repr=False)

    def snapshot(self) -> dict:
        # v68：面板上只展示用户友好的中文——error 与日志行在出快照
        # 前再过一遍净化，兜底拦住漏网的原始报错/堆栈（写入方已经
        # 净化过一次，这里是第二道防线）。
        return {
            "id": self.id,
            "mode": self.mode,
            "label": self.label,
            "status": self.status,
            "logs": [sanitize_user_log_line(line) for line in self.logs],
            "error": format_user_error(self.error) if self.error else None,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "deadline_at": self.deadline_at,
            "stop_reason": self.stop_reason,
            "stop_requested": self.stop_requested.is_set(),
            "pause_requested": self.pause_requested.is_set(),
            "metrics": dict(self.metrics),
            "progress": dict(self.progress),
        }


Executor = Callable[[WorkbenchTask, dict], None]


def wait_for_initial_monitor_cooldown(
    task: WorkbenchTask,
    config: dict,
    log: Callable[[WorkbenchTask, str], None],
) -> bool:
    """Wait for the full-flow monitor cooldown; return true when cancellation wins."""
    raw_cooldown = config.get("monitor", {}).get("initial_cooldown_minutes", 10)
    try:
        cooldown_sec = max(float(raw_cooldown), 0) * 60
    except (TypeError, ValueError):
        cooldown_sec = 10 * 60
    if cooldown_sec <= 0:
        return False
    log(task, f"发送结束，首次监测将在 {cooldown_sec / 60:g} 分钟冷却后开始")
    if task.stop_requested.wait(cooldown_sec):
        log(task, "首次监测冷却已取消")
        return True
    return False


class WorkbenchTaskRunner:
    def __init__(self, executors: dict[str, Executor] | None = None):
        self._executors = executors or {}
        self._tasks: dict[str, WorkbenchTask] = {}
        self._threads: dict[str, Thread] = {}
        self._deadline_timers: dict[str, Timer] = {}
        # 每次 start() 给任务记一个 run 世代；force_stop() 推进世代，旧线程的
        # 完成回调核对不上当前世代时直接丢弃，不得复活任务状态。
        self._generations: dict[str, int] = {}
        self._lock = Lock()

    def start(
        self,
        mode: str,
        config: dict,
        *,
        before_start: Callable[[], None] | None = None,
    ) -> dict:
        if mode not in MODE_LABELS:
            raise ValueError(f"Unsupported workbench mode: {mode}")

        with self._lock:
            active = self._active_task_locked()
            if active:
                raise TaskAlreadyRunningError(
                    f"当前已有后台任务「{active.label}」正在运行或停止中，请等待其完全结束"
                )

            task = WorkbenchTask(id=str(uuid4()), mode=mode, label=MODE_LABELS[mode])
            deadline = _deadline_from_config(mode, config)
            if deadline:
                task.deadline_at = deadline.isoformat(timespec="seconds")
            if deadline and deadline <= datetime.now():
                task.stop_requested.set()
                task.status = "stopped"
                task.stop_reason = "今日发送时间窗口已截止，后台未启动"
                task.logs.append(task.stop_reason)
                task.updated_at = datetime.now().isoformat(timespec="seconds")
                self._tasks[task.id] = task
                return task.snapshot()

            # Persist start settings under the same lock as admission. A failed
            # callback must leave no registered task or worker behind.
            if before_start is not None:
                before_start()
            self._tasks[task.id] = task
            generation = 1
            self._generations[task.id] = generation
            thread = Thread(target=self._run, args=(task, config, generation), daemon=True)
            self._threads[task.id] = thread
            if deadline:
                delay_seconds = max((deadline - datetime.now()).total_seconds(), 0)
                timer = Timer(delay_seconds, self._stop_at_deadline, args=(task.id,))
                timer.daemon = True
                self._deadline_timers[task.id] = timer
                timer.start()
            thread.start()
            return task.snapshot()

    def status(self) -> dict:
        with self._lock:
            active = self._active_task_locked()
            tasks = [task.snapshot() for task in self._tasks.values()]
            return {
                "active": active.snapshot() if active else None,
                "last_task": tasks[-1] if tasks else None,
                "tasks": tasks,
            }

    def pause(self, task_id: str, *, config_snapshot: dict | None = None) -> dict:
        """Pause a running task: the worker waits between sends until resumed.

        The task keeps its browser lock and its place in the queue; only
        ``running`` tasks can be paused. A paused task still counts as the
        active task, so no other task can start while it is paused.

        v59 图2/图3：暂停时把执行相关的配置拍一份快照存进任务上下文；
        继续时拿它和磁盘上的最新配置比对，才能可靠判断暂停期间设置
        有没有被改过（只比对、不猜，避免误报）。
        """
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                raise KeyError(task_id)
            if task.status in TERMINAL_STATUSES or task.status != "running":
                return task.snapshot()
            if config_snapshot is not None:
                task.context["pause_config_snapshot"] = deepcopy(config_snapshot)
            task.pause_requested.set()
            task.status = "paused"
            if not task.logs or task.logs[-1] != "已暂停，等你点继续再投":
                task.logs.append("已暂停，等你点继续再投")
            task.updated_at = datetime.now().isoformat(timespec="seconds")
            return task.snapshot()

    def resume(self, task_id: str) -> dict:
        """Resume a paused task; only ``paused`` tasks can be resumed."""
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                raise KeyError(task_id)
            if task.status != "paused":
                return task.snapshot()
            task.pause_requested.clear()
            task.status = "running"
            if not task.logs or task.logs[-1] != "已继续投递":
                task.logs.append("已继续投递")
            task.updated_at = datetime.now().isoformat(timespec="seconds")
            return task.snapshot()

    def skip_wait(self, task_id: str) -> dict:
        """v54 图10：跳过当前等待——只置一个事件，不停任务。

        正在风控等待/岗位间等待的发送循环看到事件就提前结束当前等待、
        继续投下一个岗位；没在等待时置上也没事，下一轮等待开始时会
        直接跳过那一轮（一次点击只跳一轮）。不存在的任务照样报 404。
        """
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                raise KeyError(task_id)
            task.wait_skip_requested.set()
            return task.snapshot()

    def stop(self, task_id: str, reason: str = "用户已请求停止") -> dict:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                raise KeyError(task_id)
            if task.status in TERMINAL_STATUSES:
                return task.snapshot()
            persist_stop = task.context.get("persist_stop")
            if callable(persist_stop):
                try:
                    persist_stop()
                finally:
                    task.stop_requested.set()
            task.stop_requested.set()
            task.pause_requested.clear()
            task.status = "stopping"
            task.stop_reason = reason
            # v60：停下时立刻清掉等待倒计时快照——以前 stop() 只改状态，
            # progress.wait 留在快照里，首页倒计时在任务停了之后还继续转；
            # 执行器自己调 _record_wait_progress(task, None) 的路径还在，
            # 这里是兜底（执行器没走到那一步时也不留残影）。
            if isinstance(task.progress, dict):
                task.progress.pop("wait", None)
            if reason and (not task.logs or task.logs[-1] != reason):
                task.logs.append(reason)
            task.updated_at = datetime.now().isoformat(timespec="seconds")
            confirmation_event = task.context.get("confirmation_event")
            if isinstance(confirmation_event, Event):
                confirmation_event.set()
            monitor_wakeup_event = task.context.get("monitor_wakeup_event")
            if isinstance(monitor_wakeup_event, Event):
                monitor_wakeup_event.set()
            return task.snapshot()

    def force_stop(self, task_id: str, reason: str = "用户已强制停止", *, wait_seconds: float = 10.0) -> dict:
        """Force a task to ``stopped`` when its worker thread will not end.

        Intended flow: ``stop()`` first, then ``force_stop()`` once the worker
        has not ended within ``wait_seconds`` (default 10s). The wait happens
        outside the lock; if the thread ends naturally inside the wait, its
        own terminal snapshot is returned and nothing is forced.

        Only task state is touched: the browser lock is NOT released, the
        worker thread is NOT killed, and the browser is NOT touched. While
        the old thread is still alive, a new task fails fast with
        ``BrowserBusyError`` -- the frontend should tell the user the previous
        task is still exiting and to retry starting in a few seconds.
        """
        with self._lock:
            task = self._tasks.get(task_id)
            thread = self._threads.get(task_id)
            if not task:
                raise KeyError(task_id)
        if thread is not None and thread.is_alive():
            thread.join(timeout=max(wait_seconds, 0.0))
        with self._lock:
            if task.status in TERMINAL_STATUSES:
                return task.snapshot()
            # 推进 run 世代：旧线程最终返回时，完成回调核对不上当前世代会被
            # 直接丢弃，不得复活任务状态。
            self._generations[task.id] = self._generations.get(task.id, 1) + 1
            task.stop_requested.set()
            task.pause_requested.clear()
            task.status = "stopped"
            task.stop_reason = reason
            task.error = None
            if isinstance(task.progress, dict) and "stage" in task.progress:
                task.progress["stage"] = "stopped"
            if reason and (not task.logs or task.logs[-1] != reason):
                task.logs.append(reason)
            task.updated_at = datetime.now().isoformat(timespec="seconds")
            confirmation_event = task.context.get("confirmation_event")
            if isinstance(confirmation_event, Event):
                confirmation_event.set()
            monitor_wakeup_event = task.context.get("monitor_wakeup_event")
            if isinstance(monitor_wakeup_event, Event):
                monitor_wakeup_event.set()
            logger.warning(
                "任务 %s（%s）执行线程在 %.1f 秒内未结束，已强制标记为 stopped；"
                "旧线程返回时将被丢弃，浏览器锁不释放",
                task.id,
                task.label,
                wait_seconds,
            )
            return task.snapshot()

    def task_context(self, task_id: str) -> dict:
        """Return the live context dict of a task (v59 图2/图3：暂停快照存在这里）。"""
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                raise KeyError(task_id)
            return task.context

    def task_snapshot(self, task_id: str) -> dict:
        """Return the current snapshot of one task by id."""
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                raise KeyError(task_id)
            return task.snapshot()

    def _is_current_run_locked(self, task_id: str, generation: int) -> bool:
        """核对完成回调的 run 世代；调用方须已持有 ``self._lock``。"""
        return self._generations.get(task_id) == generation

    def wait(self, timeout: float | None = None) -> None:
        threads = list(self._threads.values())
        for thread in threads:
            thread.join(timeout=timeout)

    def _browser_visibility_guard(self, task: WorkbenchTask, generation: int) -> None:
        """v59 图3：守望线程——任务跑着（或暂停着）时每 5 秒按开关现
        值把工作浏览器压回后台（关）或带到前台（开）。

        站点自己 window.open 出的标签会把窗口抬到前台，单次最小化
        拦不住，只能靠定期收拾；开关中途切换也靠它在 5 秒内生效。
        验证码等待期间 minimize_work_browser 自己会跳过（不藏验证
        页）。任何异常都吞掉——守望绝不能把任务拖死。
        v68：静默无窗口模式下最小化/置前都是空操作，守望线程每 5 秒
        只做一次便宜的模式判断就回去睡，不会把浏览器拉出来。
        """
        while True:
            time.sleep(5)
            with self._lock:
                current = self._generations.get(task.id) == generation
                status = task.status
            if not current or status not in {"running", "paused"}:
                return
            try:
                if get_show_browser():
                    activate_work_browser()
                else:
                    minimize_work_browser()
            except Exception:
                continue

    def _run(self, task: WorkbenchTask, config: dict, generation: int) -> None:
        # v59 图3：恢复“显示浏览器”开关（默认关）。任务开始时按配置
        # 里的开关值设好进程内全局——显隐决策每次都现读它，开关中途
        # 切换不用重启任务。把上轮可能留在前台的工作窗口由一个定时器
        # 晚 0.5 秒按开关值显/隐——不能同步做、也不能立刻另起线程做：
        # 首次调 runtime 接口要现 import httpx（约 0.3 秒纯 CPU）再加
        # 健康检查（约 0.7 秒），会抢执行器线程的 GIL、拖慢任务启动，
        # 调用方的 mock 都撤了执行器还没起（test_web_api_routes 的
        # greet 任务就是这样被拖死的，实测）。晚 0.5 秒不影响效果：
        # 新标签本来就由 cdp-proxy 在建时最小化，预压只是收拾上轮残留
        # 的窗口；0.5 秒后执行器早已起步，mock 早已生效。
        # 只给真的会碰浏览器的任务（full/collect/monitor/deliver，和下面
        # browser_execution 同一套）安排预压和守望：打招呼/打分任务根
        # 本不碰浏览器，预压只是白白拖慢任务启动——test_web_api_routes
        # 的 greet 任务就是这样被拖死的（mock 在请求返回时就撤了，执行
        # 器 import 必须在那之前完成）。
        if task.mode in {"full", "collect", "monitor", "deliver"}:
            # v68：任务开始先保证浏览器在配置要的模式里——上次“去登录”
            # 强制可见后还留在可见模式时，在这里重拉回静默，任务全程
            # 不弹窗；模式已经对就什么都不做。重拉失败时任务直接按
            # “浏览器没连上”失败，不进执行器里再失败一次。
            # v61: 任务进行中用户关了工作浏览器就别再拉起来（见
            # runtime.set_task_browser_no_relaunch）；结束时在 finally
            # 里复位。
            if not ensure_browser_mode_for_task(config):
                raise RuntimeError("浏览器没连上：工作浏览器没按要的模式启动起来，再试一次。")
            set_task_browser_no_relaunch(True)
            timer = Timer(0.5, _apply_startup_browser_visibility)
            timer.daemon = True
            timer.start()
            guard = Thread(target=self._browser_visibility_guard, args=(task, generation), daemon=True)
            guard.start()
        try:
            executor = self._executors.get(task.mode)
            if executor:
                with browser_execution() if task.mode in {"full", "collect", "monitor", "deliver"} else nullcontext():
                    executor(task, config)
            with self._lock:
                if not self._is_current_run_locked(task.id, generation):
                    # 已被 force_stop 接管：旧线程的完成回调直接丢弃，不得复活任务状态。
                    return
                if task.stop_requested.is_set():
                    task.status = "stopped"
                else:
                    task.status = "completed"
                task.updated_at = datetime.now().isoformat(timespec="seconds")
        except Exception as exc:
            with self._lock:
                if not self._is_current_run_locked(task.id, generation):
                    # 已被 force_stop 接管：旧线程的完成回调直接丢弃，不得复活任务状态。
                    return
                if task.stop_requested.is_set():
                    task.status = "stopped"
                    task.error = None
                else:
                    task.status = "failed"
                    # v68：面板上不展示原始报错——先翻成一句中文再存。
                    task.error = format_user_error(str(exc))
                task.updated_at = datetime.now().isoformat(timespec="seconds")
        finally:
            # v68：开关是浏览器模式（配置是事实来源），任务结束不再像
            # v59 那样把全局复位回关——下个任务开始时按配置重设。
            # 任务跑着时拨的开关只记了目标模式，在这里补应用（模式不
            # 一致就重拉一次）。已被 force_stop 接管的旧跑不动新任务
            # 的标签、flag 和模式。
            if task.mode in {"full", "collect", "monitor", "deliver"}:
                # v61：开关还关着（后台静默）时，任务结束就把工作
                # 标签关掉——BOSS 窗口不再留在任务栏；开关开着是
                # 用户要看，不动。只关工作标签不杀进程：进程要留着
                # 给后台巡检查登录态、下个任务启动也快。关标签失败
                # 也不影响任务收尾。先读开关值再应用待切换的模式。
                with self._lock:
                    current = self._generations.get(task.id) == generation
                if current:
                    try:
                        if not get_show_browser():
                            close_work_tabs()
                    except Exception:
                        pass
                    set_task_browser_no_relaunch(False)
                    try:
                        apply_pending_browser_mode(config)
                    except Exception:
                        pass
            with self._lock:
                timer = self._deadline_timers.pop(task.id, None)
                if self._generations.get(task.id) == generation:
                    self._generations.pop(task.id, None)
            if timer:
                timer.cancel()

    def _stop_at_deadline(self, task_id: str) -> None:
        try:
            self.stop(task_id, "已到发送时间窗口截止时间，后台自动停止")
        except KeyError:
            return

    def active_task(self) -> WorkbenchTask | None:
        """Return the currently active task, if any (v59 图3：开关实时应用）。"""
        with self._lock:
            return self._active_task_locked()

    def _active_task_locked(self) -> WorkbenchTask | None:
        for task in self._tasks.values():
            if task.status in ACTIVE_STATUSES:
                return task
        return None


def _deadline_from_config(mode: str, config: dict) -> datetime | None:
    """Resolve the automatic stop deadline for long-running/send tasks.

    投递时间窗口已取消：任务不再按窗口自动截止，始终返回 None。
    """
    return None
