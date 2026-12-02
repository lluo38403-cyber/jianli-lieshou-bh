"""v58 图3/图4：HR 回复要及时进“等你处理”，不能等 10 分钟冷却、也不能只在
独立监测模式里查。

- _execute_monitor(initial_cooldown=True) 先跑一轮监测再冷却（全流程的
  首次监测立即跑）；单独监测照旧没有冷却。
- _check_hr_replies_once 在采集结束时跑一次：有已投递的岗位就调
  check_replies，没岗位或任务已停就跳过，不拖慢、不失败采集任务。
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bosshunter.db import get_db, insert_job, update_job_status
from bosshunter.web.server import (
    _check_hr_replies_once,
    _execute_monitor,
)
from bosshunter.web.tasks import WorkbenchTask
import bosshunter.web.server as server


def _job(job_id):
    return {
        "id": job_id,
        "title": "测试工程师",
        "company": "测试公司",
        "platform": "boss",
        "url": "https://www.zhipin.com/job_detail/1.html",
        "status": "sent",
        "score": 90,
    }


class MonitorFirstCycleTests(unittest.TestCase):
    def _run_monitor(self, initial_cooldown):
        task = WorkbenchTask(id="monitor-order", mode="full", label="运行全流程")
        order = []

        def fake_cycle(task_arg, config, monitor_config, interval_min):
            order.append("cycle")
            task.stop_requested.set()
            # 生产里停任务会同时置 monitor_wakeup_event（tasks.py 的
            # stop/pause 路径），循环末尾的 wakeup_event.wait 才会立刻醒；
            # 只置 stop_requested 不置它，测试会等满 10 分钟间隔。
            wakeup = task.context.get("monitor_wakeup_event")
            if wakeup is not None:
                wakeup.set()
            return False

        def fake_cooldown(task_arg, config, log):
            order.append("cooldown")
            return False

        config = {"monitor": {"interval_minutes": 10}}
        with patch.object(server, "_run_one_monitor_cycle", side_effect=fake_cycle), \
             patch.object(server, "wait_for_initial_monitor_cooldown", side_effect=fake_cooldown), \
             patch.object(server, "_stop_for_active_platform_lock", return_value=False), \
             patch("bosshunter.executor.monitor.close_monitor_chat_target"):
            _execute_monitor(task, config, initial_cooldown=initial_cooldown)
        return order

    def test_full_flow_runs_one_cycle_before_cooldown(self):
        order = self._run_monitor(initial_cooldown=True)
        self.assertEqual(order, ["cycle", "cooldown"])

    def test_standalone_monitor_has_no_cooldown(self):
        order = self._run_monitor(initial_cooldown=False)
        self.assertEqual(order, ["cycle"])


class CollectReplyCheckTests(unittest.TestCase):
    def _run_check(self, tracked):
        task = WorkbenchTask(id="collect-order", mode="collect", label="单独采集")
        config = {"throttle": {"daily_limit": 10}}
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "bosshunter.db"
            db = get_db(db_path)
            try:
                if tracked:
                    insert_job(db, _job("tracked-1"))
                    update_job_status(db, "tracked-1", "sent")
            finally:
                db.close()
            with patch.object(server, "DATA_DIR", Path(tmp)), \
                 patch(
                     "bosshunter.executor.monitor.check_replies",
                     return_value=[{"job": {"id": "tracked-1"}}],
                 ) as check_replies:
                _check_hr_replies_once(task, config)
        return check_replies, task

    def test_checks_replies_when_tracked_jobs_exist(self):
        check_replies, task = self._run_check(tracked=True)
        check_replies.assert_called_once()
        self.assertTrue(any("查到 1 条" in log for log in task.logs))

    def test_skips_when_no_tracked_jobs(self):
        check_replies, task = self._run_check(tracked=False)
        check_replies.assert_not_called()

    def test_skips_when_task_stopped(self):
        task = WorkbenchTask(id="collect-stopped", mode="collect", label="单独采集")
        task.stop_requested.set()
        config = {"throttle": {"daily_limit": 10}}
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "bosshunter.db"
            db = get_db(db_path)
            try:
                insert_job(db, _job("tracked-1"))
                update_job_status(db, "tracked-1", "sent")
            finally:
                db.close()
            with patch.object(server, "DATA_DIR", Path(tmp)), \
                 patch(
                     "bosshunter.executor.monitor.check_replies",
                 ) as check_replies:
                _check_hr_replies_once(task, config)
        check_replies.assert_not_called()


if __name__ == "__main__":
    unittest.main()
