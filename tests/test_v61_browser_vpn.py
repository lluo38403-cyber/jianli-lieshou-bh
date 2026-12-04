"""v61：程序不受 VPN 干扰、浏览器真的能关掉、等聊天页有上限。

无浏览器、无真实外发：Chrome 启动只看传给 Popen 的参数，urllib
只看 build_opener 收到的 ProxyHandler，CDP 只用 mock。
"""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import MagicMock, Mock, patch


def _runtime_config(**overrides):
    browser = {
        "runtime": "builtin",
        "auto_start_proxy": True,
        "proxy_host": "127.0.0.1",
        "proxy_port": 3456,
        "chrome_ports": [9222, 9229, 9333],
        "auto_launch_browser": True,
    }
    browser.update(overrides)
    return {"browser": browser}


def _live_version():
    return {"Browser": "Chrome/138.0", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/browser/abc"}


class EnsureLocalNoProxyTests(unittest.TestCase):
    def test_adds_loopback_hosts_without_touching_existing_values(self):
        from bosshunter.browser.runtime import ensure_local_no_proxy

        with patch.dict(os.environ, {"NO_PROXY": "example.com", "no_proxy": ""}, clear=True):
            ensure_local_no_proxy()
            self.assertEqual(os.environ["NO_PROXY"], "example.com,127.0.0.1,localhost")
            self.assertEqual(os.environ["no_proxy"], "127.0.0.1,localhost")

    def test_second_call_does_not_duplicate(self):
        from bosshunter.browser.runtime import ensure_local_no_proxy

        with patch.dict(os.environ, {}, clear=True):
            ensure_local_no_proxy()
            first = os.environ["NO_PROXY"]
            ensure_local_no_proxy()
            self.assertEqual(os.environ["NO_PROXY"], first)
            self.assertEqual(first.count("127.0.0.1"), 1)


class LaunchNoProxyArgsTests(unittest.TestCase):
    def _patches(self, testcase):
        profile_tmp = tempfile.TemporaryDirectory()
        testcase.addCleanup(profile_tmp.cleanup)
        patches = [
            patch("bosshunter.browser.runtime.time.sleep"),
            patch("bosshunter.browser.runtime.subprocess.Popen"),
            patch("bosshunter.browser.runtime._chrome_debug_version"),
            patch("bosshunter.browser.runtime._is_port_available", return_value=True),
            patch("bosshunter.browser.runtime.get_browser_profile_dir",
                  return_value=Path(profile_tmp.name) / "profile"),
            patch("bosshunter.browser.diagnostics.discover_browsers",
                  return_value={"chrome": "C:/Chrome/chrome.exe", "edge": None}),
        ]
        mocks = [p.start() for p in patches]
        for p in patches:
            testcase.addCleanup(p.stop)
        return mocks

    def test_work_browser_launched_with_no_proxy_server(self):
        _sleep, popen, debug_version, _port, _profile, _discover = self._patches(self)
        from bosshunter.browser.runtime import launch_debuggable_browser

        debug_version.side_effect = [None, None, None, None, _live_version()]
        self.assertTrue(launch_debuggable_browser(_runtime_config()))
        argv = popen.call_args.args[0]
        self.assertIn("--no-proxy-server", argv)

    def test_app_window_launched_with_no_proxy_server(self):
        from bosshunter.app_window import launch_app_window

        profile_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(profile_tmp.cleanup)
        patches = [
            patch("bosshunter.app_window.find_app_browser", return_value="C:/Chrome/chrome.exe"),
            patch("bosshunter.app_window.subprocess.Popen"),
            patch("bosshunter.browser.runtime.pick_chrome_debug_port", return_value=9222),
            patch("bosshunter.browser.runtime._chrome_debug_version", return_value=None),
            patch("bosshunter.browser.runtime.get_browser_profile_dir",
                  return_value=Path(profile_tmp.name) / "profile"),
            patch("bosshunter.browser.runtime._record_launched_browser"),
            patch("bosshunter.app_window.resolve_window_geometry", return_value=None),
            patch("bosshunter.app_window.window_size_args", return_value=[]),
        ]
        mocks = [p.start() for p in patches]
        for p in patches:
            self.addCleanup(p.stop)
        _find, popen, _pick, _version, _profile, _record, _geom, _size = mocks
        self.assertIsNotNone(launch_app_window("http://127.0.0.1:8686/", _runtime_config()))
        argv = popen.call_args.args[0]
        self.assertIn("--no-proxy-server", argv)
        self.assertIn("--app=http://127.0.0.1:8686/", argv)


class NoProxyUrlopenTests(unittest.TestCase):
    def _response(self, payload):
        body = json.dumps(payload).encode("utf-8")
        resp = MagicMock()
        resp.read.return_value = body
        resp.__enter__.return_value = resp
        resp.__exit__.return_value = False
        opener = MagicMock()
        opener.open.return_value = resp
        return opener

    def _assert_no_proxy_handler(self, build_opener):
        build_opener.assert_called_once()
        handler = build_opener.call_args.args[0]
        import urllib.request

        self.assertIsInstance(handler, urllib.request.ProxyHandler)
        self.assertEqual(handler.proxies, {})

    def test_service_alive_check_bypasses_proxy(self):
        from bosshunter.app_window import is_our_service_alive

        opener = self._response({"status": "ok", "version": "1.1.47"})
        with patch("urllib.request.build_opener", return_value=opener) as build_opener:
            self.assertTrue(is_our_service_alive(port=8686, timeout=1.0))
        self._assert_no_proxy_handler(build_opener)

    def test_debug_page_list_bypasses_proxy(self):
        from bosshunter.app_window import _list_debug_page_urls

        opener = self._response([{"type": "page", "url": "https://www.zhipin.com/x"}])
        with patch("urllib.request.build_opener", return_value=opener) as build_opener:
            self.assertEqual(
                _list_debug_page_urls(9222), ["https://www.zhipin.com/x"]
            )
        self._assert_no_proxy_handler(build_opener)

    def test_update_version_probe_bypasses_proxy(self):
        from bosshunter.updater import _service_reports_version

        opener = self._response({"status": "ok", "version": "1.1.47"})
        with patch("urllib.request.build_opener", return_value=opener) as build_opener:
            self.assertTrue(_service_reports_version(8686, "1.1.47"))
        self._assert_no_proxy_handler(build_opener)


class NoRelaunchGuardTests(unittest.TestCase):
    def _patches(self, testcase):
        patches = [
            patch("bosshunter.browser.runtime.time.sleep"),
            patch("bosshunter.browser.runtime._is_port_available", return_value=True),
            patch("bosshunter.browser.runtime.runtime_health", return_value=None),
            patch("bosshunter.browser.runtime.runtime_targets"),
            patch("bosshunter.browser.runtime.start_runtime"),
            patch("bosshunter.browser.runtime.check_node_available",
                  return_value={"available": True, "version": "v22.1.0"}),
            patch("bosshunter.browser.runtime.launch_debuggable_browser", return_value=False),
        ]
        mocks = [p.start() for p in patches]
        for p in patches:
            testcase.addCleanup(p.stop)
        return mocks

    def tearDown(self):
        from bosshunter.browser.runtime import set_task_browser_no_relaunch

        set_task_browser_no_relaunch(False)

    def test_blocks_relaunch_after_browser_died_mid_task(self):
        _sleep, _port, _health, targets, _start, _node, launch = self._patches(self)
        from bosshunter.browser.runtime import (
            _ensure_runtime_attempt,
            ensure_runtime,
            set_task_browser_no_relaunch,
        )

        set_task_browser_no_relaunch(True)
        targets.side_effect = [None, [{"targetId": "abc"}]]
        self.assertTrue(ensure_runtime(_runtime_config(), wait_seconds=0))
        targets.side_effect = None
        targets.return_value = None
        launch.reset_mock()
        self.assertFalse(_ensure_runtime_attempt(_runtime_config(), wait_seconds=0, allow_launch=True))
        launch.assert_not_called()

    def test_first_launch_of_a_task_is_not_blocked(self):
        _sleep, _port, _health, targets, _start, _node, launch = self._patches(self)
        from bosshunter.browser.runtime import (
            _ensure_runtime_attempt,
            set_task_browser_no_relaunch,
        )

        set_task_browser_no_relaunch(True)
        targets.return_value = None
        self.assertFalse(_ensure_runtime_attempt(_runtime_config(), wait_seconds=0, allow_launch=True))
        launch.assert_called_once()

    def test_guard_off_allows_relaunch(self):
        _sleep, _port, _health, targets, _start, _node, launch = self._patches(self)
        from bosshunter.browser.runtime import (
            _ensure_runtime_attempt,
            ensure_runtime,
            set_task_browser_no_relaunch,
        )

        set_task_browser_no_relaunch(True)
        targets.side_effect = [None, [{"targetId": "abc"}]]
        self.assertTrue(ensure_runtime(_runtime_config(), wait_seconds=0))
        set_task_browser_no_relaunch(False)
        targets.side_effect = None
        targets.return_value = None
        self.assertFalse(_ensure_runtime_attempt(_runtime_config(), wait_seconds=0, allow_launch=True))
        launch.assert_called_once()

    def test_task_browser_gone_matrix(self):
        _sleep, _port, _health, targets, _start, _node, _launch = self._patches(self)
        from bosshunter.browser.runtime import (
            ensure_runtime,
            set_task_browser_no_relaunch,
            task_browser_gone,
        )

        # flag 关着：永远 False。
        targets.return_value = None
        self.assertFalse(task_browser_gone())
        # flag 开着但浏览器还没起来过：False。
        set_task_browser_no_relaunch(True)
        self.assertFalse(task_browser_gone())
        # 浏览器起来过、现在没了：True。
        targets.side_effect = [None, [{"targetId": "abc"}]]
        self.assertTrue(ensure_runtime(_runtime_config(), wait_seconds=0))
        targets.side_effect = None
        targets.return_value = None
        self.assertTrue(task_browser_gone())
        # 浏览器又在了：False。
        targets.return_value = [{"targetId": "abc"}]
        self.assertFalse(task_browser_gone())


class CloseWorkTabsTests(unittest.TestCase):
    def tearDown(self):
        from bosshunter.browser import set_verification_hold

        set_verification_hold(False)

    def test_closes_work_tabs_but_keeps_panel_tabs(self):
        from bosshunter.browser import close_work_tabs

        targets = [
            {"targetId": "panel", "url": "http://127.0.0.1:8686/"},
            {"targetId": "splash", "url": "http://127.0.0.1:51234/"},
            {"targetId": "boss", "url": "https://www.zhipin.com/job_detail/"},
            {"targetId": "start", "url": "data:text/html,xxx"},
        ]
        client = Mock()
        client.close_tab.return_value = True
        with patch("bosshunter.browser.runtime_targets", return_value=targets), \
                patch("bosshunter.browser._client", return_value=client):
            self.assertEqual(close_work_tabs(), 2)
        closed = {call.args[0] for call in client.close_tab.call_args_list}
        self.assertEqual(closed, {"boss", "start"})

    def test_verification_hold_skips_closing(self):
        from bosshunter.browser import close_work_tabs, set_verification_hold

        set_verification_hold(True)
        client = Mock()
        with patch("bosshunter.browser.runtime_targets",
                   return_value=[{"targetId": "boss", "url": "https://www.zhipin.com/"}]), \
                patch("bosshunter.browser._client", return_value=client):
            self.assertEqual(close_work_tabs(), 0)
        client.close_tab.assert_not_called()


class WaitForChatPageTests(unittest.TestCase):
    def _patches(self, testcase, targets, browser_gone=False):
        patches = [
            patch("bosshunter.executor.sender._sleep_or_stop", return_value=False),
            patch("bosshunter.executor.sender._handle_continue_chat_prompt",
                  return_value={"success": True}),
            patch("bosshunter.executor.sender.evaluate", return_value=None),
            patch("bosshunter.executor.sender.get_page_targets", return_value=targets),
            patch("bosshunter.executor.sender.close_tab"),
            patch("bosshunter.executor.sender.task_browser_gone", return_value=browser_gone),
        ]
        mocks = [p.start() for p in patches]
        for p in patches:
            testcase.addCleanup(p.stop)
        return mocks

    def _call(self, **kwargs):
        from bosshunter.executor.sender import _wait_for_chat_page

        job = {"id": "1", "company": "A", "title": "T"}
        params = {"target_id": "t1", "stop_event": Event(), "job": job}
        params.update(kwargs)
        return _wait_for_chat_page(**params)

    def test_expired_deadline_stops_with_clear_reason(self):
        logs = []
        self._patches(self, targets=[])
        result = self._call(attempts=20, log=logs.append, deadline=0.0)
        self.assertEqual(result["error"], "chat_navigation_timeout")
        self.assertIn("3 分钟", result["history_detail"])
        self.assertIn("网络", result["history_detail"])
        self.assertIn("代理", result["history_detail"])
        self.assertNotIn("VPN", result["history_detail"])
        self.assertTrue(result["skip_backoff"])
        self.assertTrue(any("3 分钟" in line for line in logs))

    def test_tab_closed_by_user_stops_immediately(self):
        self._patches(self, targets=[{"targetId": "other-tab", "url": "https://www.zhipin.com/"}])
        result = self._call(attempts=20, deadline=time.monotonic() + 180)
        self.assertEqual(result["error"], "browser_closed")
        self.assertIn("已被关闭", result["history_detail"])

    def test_browser_process_gone_mid_task_stops_immediately(self):
        self._patches(self, targets=[], browser_gone=True)
        result = self._call(attempts=20, deadline=time.monotonic() + 180)
        self.assertEqual(result["error"], "browser_closed")

    def test_empty_targets_without_gone_signal_keeps_waiting(self):
        # runtime 一时没应答（targets 为空、又不是任务中浏览器消失）
        # 不能凭一次抖动就停任务：照旧等到上限才报超时。
        self._patches(self, targets=[], browser_gone=False)
        result = self._call(attempts=1, deadline=time.monotonic() + 180)
        self.assertEqual(result["error"], "chat_navigation_timeout")
        self.assertNotEqual(result["error"], "browser_closed")


class SendLoopBrowserClosedTests(unittest.TestCase):
    def test_browser_closed_stops_the_run_after_first_job(self):
        from bosshunter.db import get_db, insert_job, update_job_greeting, update_job_status
        from bosshunter.executor import sender

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "jobs.db"
            db = get_db(db_path)
            for number in range(2):
                job_id = str(number)
                insert_job(db, {"id": job_id, "title": "Test", "company": f"Test-{job_id}",
                                "url": "https://www.zhipin.com/test"})
                update_job_status(db, job_id, "ready")
                update_job_greeting(db, job_id, "Test greeting")
            db.close()
            config = {"throttle": {}}
            closed = ({"success": False, "error": "browser_closed",
                       "history_detail": "工作浏览器已被关闭", "skip_backoff": True}, "t1")
            with patch.object(sender.RequestThrottle, "wait", return_value=False), \
                    patch.object(sender, "_send_greeting_once", return_value=closed) as outbound:
                self.assertEqual(sender.send_greetings(config, db_path=db_path), 0)
            self.assertEqual(outbound.call_count, 1)
            self.assertEqual(config["_workbench_send_report"]["stop_reason"], "browser_closed")


class TaskEndClosesWorkTabsTests(unittest.TestCase):
    def test_deliver_task_end_closes_work_tabs_when_switch_off(self):
        from bosshunter.web.tasks import WorkbenchTaskRunner

        done = Event()
        runner = WorkbenchTaskRunner({"deliver": lambda *_: done.set()})
        config = {"ui": {"show_delivery_browser": False}}
        with patch("bosshunter.web.tasks.close_work_tabs") as close_tabs, \
                patch("bosshunter.web.tasks.get_show_browser", return_value=False):
            runner.start("deliver", config)
            self.assertTrue(done.wait(timeout=5), "任务应在后台正常执行")
            runner.wait(timeout=5)
        close_tabs.assert_called_once()
        from bosshunter.browser.runtime import _task_no_relaunch

        self.assertFalse(_task_no_relaunch)

    def test_deliver_task_end_keeps_browser_when_switch_on(self):
        from bosshunter.web.tasks import WorkbenchTaskRunner

        done = Event()
        runner = WorkbenchTaskRunner({"deliver": lambda *_: done.set()})
        config = {"ui": {"show_delivery_browser": True}}
        with patch("bosshunter.web.tasks.close_work_tabs") as close_tabs, \
                patch("bosshunter.web.tasks.get_show_browser", return_value=True):
            runner.start("deliver", config)
            self.assertTrue(done.wait(timeout=5), "任务应在后台正常执行")
            runner.wait(timeout=5)
        close_tabs.assert_not_called()
