"""自动拉起带调试端口的浏览器：专用配置目录、端口选择、开关。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


def _config(**overrides):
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


def _headless_version():
    return {
        "Browser": "Chrome/159.0.8154.6",
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/159.0.0.0 Safari/537.36",
        "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/browser/abc",
    }


class LaunchDebuggableBrowserTests(unittest.TestCase):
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
            # v69 run4：TIME_WAIT 识别用的 SO_REUSEADDR 探测，默认
            # False（端口真占着时不放行）；要测的用例自己改
            # testcase._reuse_mock。
            patch("bosshunter.browser.runtime._is_port_bindable_with_reuse",
                  return_value=False),
        ]
        mocks = [p.start() for p in patches]
        for p in patches:
            testcase.addCleanup(p.stop)
        testcase._reuse_mock = mocks[-1]
        # 返回顺序与 patches 列表一致（前 6 个）：sleep, popen, debug_version, port, profile, discover
        return mocks[:6]

    def test_returns_true_without_spawning_when_debug_port_already_live(self):
        _sleep, popen, debug_version, _port, _profile, _discover = self._patches(self)
        from bosshunter.browser.runtime import launch_debuggable_browser

        # v68：可见模式才复用外来实例——静默模式下外来可见实例要跳过
        # （绝不在别人的可见浏览器里静默跑任务），所以这里按可见测。
        debug_version.return_value = _live_version()
        self.assertTrue(launch_debuggable_browser(_config(), headless=False))
        popen.assert_not_called()

    def test_spawns_chrome_with_debug_args_and_dedicated_profile(self):
        _sleep, popen, debug_version, _port, profile, _discover = self._patches(self)
        from bosshunter.browser.runtime import _AUTOMATION_START_PAGE, launch_debuggable_browser

        # v27：前 3 次是 pick_chrome_debug_port 对 9222/9229/9333 的探测，
        # 第 4 次是拉起前对选中端口的复查，第 5 次是等启动应答。
        debug_version.side_effect = [None, None, None, None, _live_version()]
        self.assertTrue(launch_debuggable_browser(_config()))
        popen.assert_called_once()
        argv = popen.call_args.args[0]
        self.assertEqual(argv[0], "C:/Chrome/chrome.exe")
        self.assertIn("--remote-debugging-port=9222", argv)
        # 回归：--disable-blink-features=AutomationControlled 只会让
        # Chrome 顶上挂一条“不受支持的命令行标记”警告；CDP 直连的真人
        # Chrome 里 navigator.webdriver 本来就是 false，不需要它。
        self.assertNotIn("--disable-blink-features=AutomationControlled", argv)
        self.assertIn(f"--user-data-dir={profile.return_value}", argv)
        # 起始页不再是孤零零的 about:blank 白屏，是一句中文说明。
        self.assertNotIn("about:blank", argv)
        self.assertEqual(argv[-1], _AUTOMATION_START_PAGE)
        self.assertTrue(argv[-1].startswith("data:text/html,"))
        profile.assert_called_once()

    def test_skips_port_occupied_by_non_chrome_process(self):
        _sleep, popen, debug_version, port_available, _profile, _discover = self._patches(self)
        from bosshunter.browser.runtime import launch_debuggable_browser

        debug_version.side_effect = [None, None, None, None, _live_version()]
        port_available.side_effect = lambda host, port: port != 9222
        self.assertTrue(launch_debuggable_browser(_config()))
        argv = popen.call_args.args[0]
        self.assertIn("--remote-debugging-port=9229", argv)

    def test_uses_edge_when_chrome_missing(self):
        _sleep, popen, debug_version, _port, _profile, discover = self._patches(self)
        from bosshunter.browser.runtime import launch_debuggable_browser

        discover.return_value = {"chrome": None, "edge": "C:/Edge/msedge.exe"}
        debug_version.side_effect = [None, None, None, None, _live_version()]
        self.assertTrue(launch_debuggable_browser(_config()))
        self.assertEqual(popen.call_args.args[0][0], "C:/Edge/msedge.exe")

    def test_returns_false_without_any_browser(self):
        _sleep, popen, debug_version, _port, _profile, discover = self._patches(self)
        from bosshunter.browser.runtime import launch_debuggable_browser

        discover.return_value = {"chrome": None, "edge": None}
        debug_version.return_value = None
        self.assertFalse(launch_debuggable_browser(_config()))
        popen.assert_not_called()

    def test_returns_false_when_auto_launch_disabled(self):
        _sleep, popen, debug_version, _port, _profile, _discover = self._patches(self)
        from bosshunter.browser.runtime import launch_debuggable_browser

        debug_version.return_value = None
        self.assertFalse(launch_debuggable_browser(_config(auto_launch_browser=False)))
        popen.assert_not_called()

    def test_returns_false_when_runtime_not_builtin(self):
        _sleep, popen, debug_version, _port, _profile, _discover = self._patches(self)
        from bosshunter.browser.runtime import launch_debuggable_browser

        debug_version.return_value = None
        self.assertFalse(launch_debuggable_browser(_config(runtime="external")))
        popen.assert_not_called()

    def test_returns_false_when_browser_never_answers_debug_port(self):
        _sleep, popen, debug_version, _port, _profile, _discover = self._patches(self)
        from bosshunter.browser.runtime import launch_debuggable_browser

        # 假时钟：每次取时间前进 1 秒，让 15 秒的等启动循环立刻走完，
        # 不然这个测试要实等 15 秒。
        clock = {"t": 1000.0}

        def _fake_time():
            clock["t"] += 1.0
            return clock["t"]

        with patch("bosshunter.browser.runtime.time.time", side_effect=_fake_time):
            debug_version.return_value = None
            self.assertFalse(launch_debuggable_browser(_config()))
        popen.assert_called_once()

    def test_retries_port_scan_when_ports_release_after_stop(self):
        _sleep, popen, debug_version, port_available, _profile, _discover = self._patches(self)
        import bosshunter.browser.runtime as rt
        from bosshunter.browser.runtime import launch_debuggable_browser

        # v69：刚停掉旧实例时三个调试端口可能还被没死透的子进程占着
        # （应答不到、也绑不上），前两轮扫描全占着、第三轮才释放——
        # 必须等到端口释放再拉新实例，而不是立刻报 False（T2b 实测
        # 就是这么失败的）。sleep 已 mock，真实时间不流逝。
        rt._launched_browser = None
        debug_version.side_effect = [None] * 7 + [_live_version()]
        port_available.side_effect = [False] * 6 + [True]
        self.assertTrue(launch_debuggable_browser(_config()))
        popen.assert_called_once()
        argv = popen.call_args.args[0]
        self.assertIn("--remote-debugging-port=9222", argv)

    def test_returns_false_when_ports_never_release(self):
        _sleep, popen, debug_version, port_available, _profile, _discover = self._patches(self)
        import bosshunter.browser.runtime as rt
        from bosshunter.browser.runtime import launch_debuggable_browser

        # v69：端口 10 秒都不释放就照实报失败，不无限等。假时钟让
        # 10 秒的扫描重试立刻走完。
        rt._launched_browser = None
        clock = {"t": 1000.0}

        def _fake_time():
            clock["t"] += 1.0
            return clock["t"]

        with patch("bosshunter.browser.runtime.time.time", side_effect=_fake_time):
            debug_version.return_value = None
            port_available.return_value = False
            self.assertFalse(launch_debuggable_browser(_config()))
        popen.assert_not_called()

    def test_headed_request_does_not_reuse_headless_answerer(self):
        _sleep, popen, debug_version, _port, _profile, _discover = self._patches(self)
        import bosshunter.browser.runtime as rt
        from bosshunter.browser.runtime import launch_debuggable_browser

        # v69 run4：刚停掉的无头实例还在应答时，不能把它当成可见实例
        # 复用（旧代码直接 return True，不拉新实例、也不写记录，调用
        # 方以为切好了其实没浏览器）。必须等它死透；10 秒还没死就照
        # 实报失败，不谎称成功。假时钟让 10 秒扫描立刻走完。
        rt._launched_browser = None
        clock = {"t": 1000.0}

        def _fake_time():
            clock["t"] += 1.0
            return clock["t"]

        with patch("bosshunter.browser.runtime.time.time", side_effect=_fake_time):
            debug_version.return_value = _headless_version()
            self.assertFalse(launch_debuggable_browser(_config(), headless=False))
        popen.assert_not_called()

    def test_timewait_port_used_when_reuse_bindable(self):
        _sleep, popen, debug_version, port_available, _profile, _discover = self._patches(self)
        import bosshunter.browser.runtime as rt
        from bosshunter.browser.runtime import launch_debuggable_browser

        # v69 run4：刚死掉的 Chrome 留下的 TIME_WAIT 端口没进程占着、
        # 不应答，普通 bind 也失败，但 SO_REUSEADDR 能绑上、新 Chrome
        # 照样能用——直接选它，别等满 10 秒再失败。
        rt._launched_browser = None
        debug_version.side_effect = [None, None, None, None, _live_version()]
        port_available.return_value = False
        self._reuse_mock.return_value = True
        self.assertTrue(launch_debuggable_browser(_config()))
        popen.assert_called_once()
        argv = popen.call_args.args[0]
        self.assertIn("--remote-debugging-port=9222", argv)


class EnsureRuntimeLaunchTests(unittest.TestCase):
    def _patches(self, testcase):
        patches = [
            patch("bosshunter.browser.runtime.time.sleep"),
            patch("bosshunter.browser.runtime._is_port_available", return_value=True),
            patch("bosshunter.browser.runtime.runtime_health", return_value=None),
            patch("bosshunter.browser.runtime.runtime_targets"),
            patch("bosshunter.browser.runtime.start_runtime"),
            patch("bosshunter.browser.runtime.check_node_available",
                  return_value={"available": True, "version": "v22.1.0"}),
            patch("bosshunter.browser.runtime.launch_debuggable_browser", return_value=True),
        ]
        mocks = [p.start() for p in patches]
        for p in patches:
            testcase.addCleanup(p.stop)
        # 返回顺序：sleep, port, health, targets, start, node, launch
        return mocks

    def test_launches_browser_when_proxy_up_but_chrome_missing(self):
        _sleep, _port, _health, targets, start, _node, launch = self._patches(self)
        from bosshunter.browser.runtime import ensure_runtime

        # 初始检查、启动后第一次探测都没目标；拉起后再次探测连上。
        targets.side_effect = [None, None, [{"targetId": "abc"}]]
        self.assertTrue(ensure_runtime(_config(), wait_seconds=0))
        launch.assert_called_once()
        start.assert_called_once()

    def test_does_not_launch_when_allow_launch_false(self):
        _sleep, _port, _health, targets, start, _node, launch = self._patches(self)
        from bosshunter.browser.runtime import ensure_runtime

        targets.return_value = None
        self.assertFalse(ensure_runtime(_config(), wait_seconds=0, allow_launch=False))
        launch.assert_not_called()
        # v25：allow_launch=False 时根本不调 start_runtime，重试那次
        # 也只是等 targets——所以 start 一次都没调过。
        self.assertEqual(start.call_count, 0)


class DiagnosticsLaunchFlagTests(unittest.TestCase):
    def test_run_browser_diagnostics_passes_allow_launch_through(self):
        from bosshunter.browser import diagnostics as diagnostics_module

        with (
            patch.object(diagnostics_module, "check_node_available",
                         return_value={"available": True, "version": "v22.1.0"}),
            patch.object(diagnostics_module, "ensure_runtime", return_value=True) as ensure,
            patch.object(diagnostics_module, "runtime_health",
                         return_value={"browserProduct": "Chrome/138.0", "browserName": "Google Chrome"}),
            patch.object(diagnostics_module, "runtime_targets",
                         return_value=[{"targetId": "1", "url": "https://www.zhipin.com"}]),
            # 标签页直接从 targets 里找，不再走 facade 的 find_*_tab。
        ):
            diagnostics_module.run_browser_diagnostics(_config(), allow_launch=False)
            ensure.assert_called_once()
            self.assertEqual(ensure.call_args.kwargs, {"allow_launch": False, "wait_seconds": 5.0})
            ensure.reset_mock()
            diagnostics_module.run_browser_diagnostics(_config())
            self.assertEqual(ensure.call_args.kwargs, {"allow_launch": True, "wait_seconds": 15.0})


class CdpProxyEdgePortTests(unittest.TestCase):
    def test_proxy_discovers_edge_devtools_active_port(self):
        proxy = Path(__file__).resolve().parent.parent / "src" / "bosshunter" / "browser" / "runtime" / "cdp-proxy.mjs"
        text = proxy.read_text(encoding="utf-8")
        self.assertIn("Microsoft/Edge/User Data/DevToolsActivePort", text)
        self.assertIn("Microsoft Edge/DevToolsActivePort", text)
        self.assertIn(".config/microsoft-edge/DevToolsActivePort", text)


if __name__ == "__main__":
    unittest.main()
