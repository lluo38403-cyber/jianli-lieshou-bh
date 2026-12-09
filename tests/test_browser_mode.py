"""Browser mode switching tests (v68).

Covers: headless/headed launch args, our-instance reuse vs stop+relaunch
on mode mismatch, foreign-instance port skipping for headless, the
switch <-> desired-mode sync, request/apply mode deferral, the captcha
headless relaunch, and the user-facing error/log sanitizer. No real
Chrome is launched anywhere in this file.
"""

import json
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bosshunter.browser import (
    apply_pending_browser_mode,
    browser_is_headless,
    ensure_browser_mode_for_task,
    get_browser_mode,
    request_browser_mode,
    set_show_browser,
)
from bosshunter.browser.runtime import (
    get_desired_headless,
    get_panel_profile_dir,
    get_work_browser_status,
    pick_panel_debug_port,
    set_desired_headless,
)
from bosshunter.user_errors import format_user_error, sanitize_user_log_line
from bosshunter.web.tasks import WorkbenchTask

_CONFIG = {
    "browser": {
        "runtime": "builtin",
        "auto_start_proxy": True,
        "auto_launch_browser": True,
        "chrome_ports": [9222, 9229, 9333],
    }
}


def _alive_proc():
    proc = Mock()
    proc.poll.return_value = None
    proc.pid = 1234
    return proc


class LaunchHeadlessArgsTests(unittest.TestCase):
    def _launch(self, headless, debug_side_effect):
        from bosshunter.browser.runtime import launch_debuggable_browser

        popen = Mock()
        popen.return_value = _alive_proc()
        with (
            patch("bosshunter.browser.runtime._our_launched_record", return_value=None),
            patch("bosshunter.browser.runtime._chrome_debug_version", side_effect=debug_side_effect),
            patch("bosshunter.browser.runtime._is_port_available", return_value=True),
            patch("bosshunter.browser.runtime.get_browser_profile_dir", return_value=Path("/tmp/profile")),
            patch("bosshunter.browser.diagnostics.resolve_browser_executable",
                  return_value={"executable": "chrome"}),
            patch("bosshunter.browser.runtime._record_launched_browser") as record,
            patch("bosshunter.browser.runtime.subprocess.Popen", popen),
            patch("pathlib.Path.mkdir", return_value=None),
        ):
            result = launch_debuggable_browser(_CONFIG, headless=headless)
        return result, popen, record

    def test_headless_launch_adds_headless_new_and_records_mode(self):
        # Port scan: 9222 free; wait loop: port answers.
        result, popen, record = self._launch(True, [None, {"Browser": "x"}])
        self.assertTrue(result)
        args = popen.call_args.args[0]
        self.assertIn("--headless=new", args)
        self.assertIn("--remote-debugging-port=9222", args)
        self.assertTrue(record.call_args.kwargs["headless"])

    def test_headed_launch_has_no_headless_flag(self):
        result, popen, record = self._launch(False, [None, {"Browser": "x"}])
        self.assertTrue(result)
        args = popen.call_args.args[0]
        self.assertNotIn("--headless=new", args)
        self.assertFalse(record.call_args.kwargs["headless"])

    def test_headless_launch_skips_foreign_headed_port(self):
        # 9222 is a foreign headed instance (answers); 9229 is free.
        result, popen, record = self._launch(True, [{"Browser": "x"}, None, {"Browser": "x"}])
        self.assertTrue(result)
        args = popen.call_args.args[0]
        self.assertIn("--remote-debugging-port=9229", args)
        self.assertIn("--headless=new", args)

    def test_headed_launch_reuses_foreign_headed_port(self):
        from bosshunter.browser.runtime import launch_debuggable_browser

        with (
            patch("bosshunter.browser.runtime._our_launched_record", return_value=None),
            patch("bosshunter.browser.runtime._chrome_debug_version", return_value={"Browser": "x"}),
            patch("bosshunter.browser.runtime.subprocess.Popen") as popen,
        ):
            self.assertTrue(launch_debuggable_browser(_CONFIG, headless=False))
        popen.assert_not_called()


class OurInstanceModeTests(unittest.TestCase):
    def test_reuse_when_mode_matches(self):
        from bosshunter.browser.runtime import launch_debuggable_browser

        record = {"pid": 111, "port": 9222, "headless": True, "proc": _alive_proc()}
        with (
            patch("bosshunter.browser.runtime._our_launched_record", return_value=record),
            patch("bosshunter.browser.runtime._chrome_debug_version", return_value={"Browser": "x"}),
            patch("bosshunter.browser.runtime.subprocess.Popen") as popen,
        ):
            self.assertTrue(launch_debuggable_browser(_CONFIG, headless=True))
        popen.assert_not_called()

    def test_stop_and_relaunch_when_mode_differs(self):
        from bosshunter.browser.runtime import launch_debuggable_browser

        record = {"pid": 111, "port": 9222, "headless": False, "proc": _alive_proc()}
        # mode check answers, re-check answers, port scan: 9222 free now,
        # wait loop: port answers.
        debug = iter([{"Browser": "x"}, {"Browser": "x"}, None, {"Browser": "x"}])
        popen = Mock()
        popen.return_value = _alive_proc()
        with (
            patch("bosshunter.browser.runtime._our_launched_record", return_value=record),
            patch("bosshunter.browser.runtime._chrome_debug_version", side_effect=lambda p: next(debug)),
            patch("bosshunter.browser.runtime.stop_launched_browser") as stop,
            patch("bosshunter.browser.runtime._is_port_available", return_value=True),
            patch("bosshunter.browser.runtime.get_browser_profile_dir", return_value=Path("/tmp/profile")),
            patch("bosshunter.browser.diagnostics.resolve_browser_executable",
                  return_value={"executable": "chrome"}),
            patch("bosshunter.browser.runtime._record_launched_browser"),
            patch("bosshunter.browser.runtime.subprocess.Popen", popen),
            patch("pathlib.Path.mkdir", return_value=None),
        ):
            self.assertTrue(launch_debuggable_browser(_CONFIG, headless=True))
        stop.assert_called_once_with(which="work")
        self.assertIn("--headless=new", popen.call_args.args[0])


class PanelSplitTests(unittest.TestCase):
    def test_panel_profile_dir_differs_from_work_profile(self):
        from bosshunter.browser.runtime import get_browser_profile_dir

        self.assertNotEqual(get_panel_profile_dir(), get_browser_profile_dir())
        self.assertEqual(get_panel_profile_dir().name, "panel-profile")

    def test_panel_profile_dir_env_override(self):
        with patch.dict(os.environ, {"BOSSHUNTER_PANEL_PROFILE_DIR": "/tmp/panel-x"}):
            self.assertEqual(get_panel_profile_dir(), Path("/tmp/panel-x"))

    def test_pick_panel_debug_port_defaults_do_not_overlap_work_ports(self):
        with (
            patch("bosshunter.browser.runtime._chrome_debug_version", return_value=None),
            patch("bosshunter.browser.runtime._is_port_available", return_value=True),
        ):
            self.assertEqual(pick_panel_debug_port(None), 9233)
        self.assertNotIn(9233, _CONFIG["browser"]["chrome_ports"])


class DesiredModeTests(unittest.TestCase):
    def test_desired_headless_follows_config_switch(self):
        # v69：先撤掉进程内覆盖——别的测试文件可能留下了开关状态，
        # 本用例只验“按配置现算”，不依赖执行顺序。
        set_desired_headless(None)
        self.assertTrue(get_desired_headless({"ui": {"show_delivery_browser": False}}))
        self.assertFalse(get_desired_headless({"ui": {"show_delivery_browser": True}}))

    def test_set_show_browser_syncs_desired_headless(self):
        try:
            set_show_browser(True)
            self.assertFalse(get_desired_headless(None))
            set_show_browser(False)
            self.assertTrue(get_desired_headless(None))
        finally:
            set_show_browser(False)

    def test_get_browser_mode_prefers_live_instance(self):
        with patch("bosshunter.browser.get_work_browser_status",
                   return_value={"running": True, "headless": True, "port": 9222}):
            self.assertEqual(get_browser_mode(), "silent")
            self.assertTrue(browser_is_headless())
        with patch("bosshunter.browser.get_work_browser_status",
                   return_value={"running": True, "headless": False, "port": 9222}):
            self.assertEqual(get_browser_mode(), "visible")
            self.assertFalse(browser_is_headless())

    def test_get_browser_mode_falls_back_to_switch_when_not_running(self):
        try:
            set_show_browser(False)
            with patch("bosshunter.browser.get_work_browser_status",
                       return_value={"running": False, "headless": None, "port": None}):
                self.assertEqual(get_browser_mode(), "silent")
            set_show_browser(True)
            with patch("bosshunter.browser.get_work_browser_status",
                       return_value={"running": False, "headless": None, "port": None}):
                self.assertEqual(get_browser_mode(), "visible")
        finally:
            set_show_browser(False)


class RequestModeTests(unittest.TestCase):
    def test_defer_during_task_does_not_relaunch(self):
        try:
            with patch("bosshunter.browser._relaunch_work_browser") as relaunch:
                result = request_browser_mode(True, defer=True)
            relaunch.assert_not_called()
            self.assertFalse(result["applied"])
            self.assertTrue(result["deferred"])
            self.assertEqual(result["mode"], "visible")
        finally:
            set_show_browser(False)

    def test_immediate_switch_relaunches_when_running(self):
        try:
            with (
                patch("bosshunter.browser.get_work_browser_status",
                      return_value={"running": True, "headless": True, "port": 9222}),
                patch("bosshunter.browser._relaunch_work_browser", return_value=True) as relaunch,
            ):
                result = request_browser_mode(True)
            relaunch.assert_called_once_with(headless=False)
            self.assertTrue(result["applied"])
            self.assertFalse(result["deferred"])
        finally:
            set_show_browser(False)

    def test_silent_switch_with_no_browser_does_not_launch_one(self):
        try:
            with (
                patch("bosshunter.browser.get_work_browser_status",
                      return_value={"running": False, "headless": None, "port": None}),
                patch("bosshunter.browser._relaunch_work_browser") as relaunch,
            ):
                result = request_browser_mode(False)
            relaunch.assert_not_called()
            self.assertTrue(result["applied"])
        finally:
            set_show_browser(False)

    def test_no_switch_during_verification_hold(self):
        from bosshunter.browser import set_verification_hold

        try:
            set_verification_hold(True)
            with patch("bosshunter.browser._relaunch_work_browser") as relaunch:
                result = request_browser_mode(True)
            relaunch.assert_not_called()
            self.assertTrue(result["deferred"])
        finally:
            set_verification_hold(False)
            set_show_browser(False)

    def test_apply_pending_noop_when_mode_matches(self):
        try:
            set_show_browser(False)
            with (
                patch("bosshunter.browser.get_work_browser_status",
                      return_value={"running": True, "headless": True, "port": 9222}),
                patch("bosshunter.browser._relaunch_work_browser") as relaunch,
            ):
                result = apply_pending_browser_mode({"ui": {"show_delivery_browser": False}})
            relaunch.assert_not_called()
            self.assertTrue(result["applied"])
        finally:
            set_show_browser(False)

    def test_apply_pending_relaunches_from_config_after_captcha(self):
        # Captcha relaunch left the in-memory switch ON; task end must
        # still switch back to silent per the saved config.
        try:
            set_show_browser(True)
            with (
                patch("bosshunter.browser.get_work_browser_status",
                      return_value={"running": True, "headless": False, "port": 9222}),
                patch("bosshunter.browser._relaunch_work_browser", return_value=True) as relaunch,
            ):
                result = apply_pending_browser_mode({"ui": {"show_delivery_browser": False}})
            relaunch.assert_called_once_with(headless=True)
            self.assertTrue(result["applied"])
            # apply_pending syncs the in-memory switch back to the config value.
            from bosshunter.browser import get_show_browser

            self.assertFalse(get_show_browser())
        finally:
            set_show_browser(False)


class TaskModeTests(unittest.TestCase):
    def test_ensure_mode_relaunches_when_login_left_browser_visible(self):
        try:
            with (
                patch("bosshunter.browser.get_work_browser_status",
                      return_value={"running": True, "headless": False, "port": 9222}),
                patch("bosshunter.browser._relaunch_work_browser", return_value=True) as relaunch,
            ):
                self.assertTrue(ensure_browser_mode_for_task({"ui": {"show_delivery_browser": False}}))
            relaunch.assert_called_once_with(headless=True)
        finally:
            set_show_browser(False)

    def test_ensure_mode_noop_when_already_silent(self):
        try:
            with (
                patch("bosshunter.browser.get_work_browser_status",
                      return_value={"running": True, "headless": True, "port": 9222}),
                patch("bosshunter.browser._relaunch_work_browser") as relaunch,
            ):
                self.assertTrue(ensure_browser_mode_for_task({"ui": {"show_delivery_browser": False}}))
            relaunch.assert_not_called()
        finally:
            set_show_browser(False)

    def test_ensure_mode_noop_when_browser_not_running(self):
        try:
            with (
                patch("bosshunter.browser.get_work_browser_status",
                      return_value={"running": False, "headless": None, "port": None}),
                patch("bosshunter.browser._relaunch_work_browser") as relaunch,
            ):
                self.assertTrue(ensure_browser_mode_for_task({"ui": {"show_delivery_browser": False}}))
            relaunch.assert_not_called()
        finally:
            set_show_browser(False)


class UserErrorTests(unittest.TestCase):
    def test_technical_error_becomes_one_chinese_sentence(self):
        text = format_user_error("Traceback (most recent call last):\n  File \"x.py\", line 3\nConnectionResetError: [Errno 104] Connection reset by peer")
        self.assertNotIn("Traceback", text)
        self.assertNotIn("File ", text)
        self.assertIn("浏览器", text)
        self.assertNotIn("\n", text)

    def test_chinese_business_sentence_passes_through(self):
        self.assertEqual(format_user_error("登录状态异常，请重新登录。"), "登录状态异常，请重新登录。")

    def test_empty_and_none(self):
        self.assertEqual(format_user_error(""), "")
        self.assertEqual(format_user_error(None), "")

    def test_snapshot_sanitizes_error_and_logs(self):
        task = WorkbenchTask(id="t1", mode="full", label="x", status="failed")
        task.error = "Traceback (most recent call last):\n  File \"x.py\", line 3\nValueError: boom"
        task.logs = ["开始采集岗位", "Traceback (most recent call last):\n  File \"x.py\", line 3\nValueError: boom"]
        snap = task.snapshot()
        self.assertNotIn("Traceback", snap["error"])
        self.assertNotIn("File ", snap["error"])
        self.assertTrue(all("Traceback" not in line for line in snap["logs"]))
        self.assertIn("开始采集岗位", snap["logs"])

    def test_sanitize_log_line_keeps_business_lines(self):
        self.assertEqual(sanitize_user_log_line("开始采集岗位"), "开始采集岗位")
        self.assertEqual(sanitize_user_log_line(""), "")


class CaptchaHeadlessTests(unittest.TestCase):
    def test_captcha_in_headless_relaunches_visible_and_fails_job(self):
        import tempfile

        from bosshunter import antibot
        from bosshunter.db import get_db, resolve_verification_hold

        with tempfile.TemporaryDirectory() as tmp:
            db = get_db(Path(tmp) / "holds.db")

            def fake_evaluate(target_id, js):
                return json.dumps({"risk": "captcha", "evidence": "captcha_url", "url": "https://x/verify"})

            threading.Timer(
                0.2,
                lambda: resolve_verification_hold(get_db(Path(tmp) / "holds.db"), 1),
            ).start()
            with (
                patch("bosshunter.browser.browser_is_headless", return_value=True),
                patch("bosshunter.browser.request_browser_mode", return_value={"applied": True}) as req,
                patch("bosshunter.browser.new_tab", return_value="new-target") as new_tab,
                patch("bosshunter.browser.activate_tab") as activate,
            ):
                result = antibot.handle_page_risk(
                    "target-1", "boss",
                    {"_db": db, "_captcha_wait_timeout_s": 5.0},
                    evaluate_fn=fake_evaluate,
                )
            db.close()
        req.assert_called_once_with(True)
        new_tab.assert_called_once_with("https://x/verify", background=False)
        activate.assert_called_once_with("new-target")
        # The relaunched job fails as captcha (its tab died); the next
        # jobs continue in the visible browser.
        self.assertEqual(result, "captcha")


class EnsureRuntimeRealPathTests(unittest.TestCase):
    """v69: the real ensure_runtime path — _relaunch_work_browser NOT mocked.

    Only the process/IO boundary is faked (proxy /health + /targets, our
    launch record, the Chrome launch itself). The branch logic in
    _ensure_runtime_attempt, _relaunch_for_mode and the ensure_runtime
    retry guard all run for real — this is the path the old 28 tests
    never exercised, and the one the v68 GUI tests proved broken (switch
    reported success while the browser stayed in the old mode).
    """

    def setUp(self):
        import bosshunter.browser.runtime as rt

        self.rt = rt
        # Fake world: what our record says vs what the proxy reports.
        self.world = {
            "record": {"pid": 111, "port": 9222, "headless": True, "proc": _alive_proc()},
            "health_port": 9222,
            "health_product": "HeadlessChrome/159.0.0.0",
            "targets": True,
        }
        self.launches = []
        self.launch_mode = "flip"  # "flip" | "stuck-proxy" | "fail"
        self._patchers = []

        def _targets(browser=None):
            return [{"targetId": "t"}] if self.world["targets"] else None

        def _health(config=None):
            return {
                "runtime": "bosshunter",
                "status": "ok",
                "chromePort": self.world["health_port"],
                "browserProduct": self.world["health_product"],
            }

        def _record():
            rec = self.world["record"]
            return dict(rec) if rec is not None else None

        def _launch(browser=None, target_url=None, headless=None):
            self.launches.append(headless)
            if self.launch_mode == "fail":
                return False
            want = headless if headless is not None else True
            if self.launch_mode == "stuck-proxy":
                # New visible instance on a new port, but the proxy is
                # still stuck on the old headless one.
                self.world["record"] = {"pid": 222, "port": 9229, "headless": False, "proc": _alive_proc()}
                return True
            self.world["record"] = {"pid": 111, "port": 9222, "headless": bool(want), "proc": _alive_proc()}
            self.world["health_port"] = 9222
            self.world["health_product"] = "HeadlessChrome/159.0.0.0" if want else "Chrome/159.0.8154.6"
            return True

        for target, value in [
            ("bosshunter.browser.runtime.runtime_targets", _targets),
            ("bosshunter.browser.runtime.runtime_health", _health),
            ("bosshunter.browser.runtime._our_launched_record", _record),
            ("bosshunter.browser.runtime.launch_debuggable_browser", _launch),
            ("bosshunter.browser.runtime._reconnect_runtime_to_our_port", Mock()),
            ("bosshunter.browser.runtime.time.sleep", Mock()),
        ]:
            p = patch(target, value)
            p.start()
            self._patchers.append(p)
        p = patch.object(rt, "_task_no_relaunch", False)
        p.start()
        self._patchers.append(p)

    def tearDown(self):
        for p in self._patchers:
            p.stop()
        from bosshunter.browser import set_show_browser
        from bosshunter.browser.runtime import set_desired_headless

        set_show_browser(False)
        set_desired_headless(None)

    def _status(self):
        rec = self.world["record"]
        if rec is None:
            return {"running": False, "headless": None, "port": None}
        return {"running": True, "headless": bool(rec["headless"]), "port": rec["port"]}

    def test_request_mode_silent_to_visible_relaunches_for_real(self):
        # T2 at unit level: the switch must really relaunch, not just
        # report applied=True while the browser stays headless.
        with patch("bosshunter.browser.get_work_browser_status", side_effect=lambda: self._status()):
            result = request_browser_mode(True)
        self.assertTrue(result["applied"])
        self.assertEqual(self.launches, [False])
        self.assertFalse(self.world["record"]["headless"])
        self.assertEqual(self.world["health_product"], "Chrome/159.0.8154.6")

    def test_request_mode_visible_to_silent_relaunches_for_real(self):
        self.world["record"]["headless"] = False
        self.world["health_product"] = "Chrome/159.0.8154.6"
        with patch("bosshunter.browser.get_work_browser_status", side_effect=lambda: self._status()):
            result = request_browser_mode(False)
        self.assertTrue(result["applied"])
        self.assertEqual(self.launches, [True])
        self.assertTrue(self.world["record"]["headless"])
        self.assertEqual(self.world["health_product"], "HeadlessChrome/159.0.0.0")

    def test_visible_reuses_foreign_browser_without_relaunch(self):
        from bosshunter.browser.runtime import ensure_runtime

        self.world["record"] = None
        self.world["health_port"] = 9222
        self.world["health_product"] = "Chrome/159.0.8154.6"
        self.assertTrue(ensure_runtime(_CONFIG, headless=False))
        self.assertEqual(self.launches, [])

    def test_detection_mode_never_relaunches_on_wrong_mode(self):
        from bosshunter.browser.runtime import ensure_runtime

        self.assertTrue(ensure_runtime(_CONFIG, headless=False, allow_launch=False))
        self.assertEqual(self.launches, [])

    def test_no_relaunch_during_task_keeps_running_mode(self):
        from bosshunter.browser.runtime import ensure_runtime

        with patch.object(self.rt, "_task_no_relaunch", True):
            self.assertTrue(ensure_runtime(_CONFIG, headless=False))
        self.assertEqual(self.launches, [])

    def test_failed_relaunch_reports_failure_not_success(self):
        from bosshunter.browser.runtime import ensure_runtime

        self.launch_mode = "fail"
        self.assertFalse(ensure_runtime(_CONFIG, headless=False))
        self.assertEqual(self.launches, [False])
        self.assertTrue(self.world["record"]["headless"])

    def test_visible_switch_fails_when_proxy_stays_on_headless(self):
        # Stop failed / proxy stuck on the old headless instance: the
        # relaunch poll times out and even the retry must not report
        # success just because targets exist.
        from bosshunter.browser.runtime import ensure_runtime

        self.launch_mode = "stuck-proxy"
        self.assertFalse(ensure_runtime(_CONFIG, headless=False, wait_seconds=0))
        self.assertEqual(self.launches, [False])


class StopLaunchedBrowserRealTests(unittest.TestCase):
    """v69: stop really stops a real process (zombie-reaping fix).

    Old _kill_process_tree judged liveness with os.kill(pid, 0), which
    still reports a zombie as alive — both waits burned full timeout and
    the stop was misreported as failed. With the Popen handle, poll()
    reaps the zombie and the verdict is True within ~1s.
    """

    def test_kill_process_tree_reaps_zombie_child_fast(self):
        from bosshunter.browser.runtime import _kill_process_tree

        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            started = time.time()
            self.assertTrue(_kill_process_tree(proc.pid, timeout=5, proc=proc))
            self.assertLess(time.time() - started, 8.0)
            self.assertIsNotNone(proc.poll())
        finally:
            try:
                proc.kill()
            except Exception:
                pass

    def test_kill_process_tree_sigterm_ignored_still_dies(self):
        from bosshunter.browser.runtime import _kill_process_tree

        proc = subprocess.Popen(
            [sys.executable, "-c",
             "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"],
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            self.assertTrue(_kill_process_tree(proc.pid, timeout=1, proc=proc))
            self.assertIsNotNone(proc.poll())
        finally:
            try:
                proc.kill()
            except Exception:
                pass

    def test_stop_launched_browser_stops_real_record(self):
        import bosshunter.browser.runtime as rt

        profile = "/tmp/v69-stop-test-profile"
        port = 19399
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)",
             f"--user-data-dir={profile}", f"--remote-debugging-port={port}"],
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        old_record = rt._launched_browser
        try:
            rt._launched_browser = {
                "pid": proc.pid, "port": port, "profile_dir": profile,
                "proc": proc, "headless": True,
            }
            with (
                patch("bosshunter.browser.runtime._read_browser_state", return_value=None),
                patch("bosshunter.browser.runtime._clear_browser_state"),
            ):
                self.assertTrue(rt.stop_launched_browser(which="work", timeout=5))
            self.assertIsNotNone(proc.poll())
        finally:
            rt._launched_browser = old_record
            try:
                proc.kill()
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main()
