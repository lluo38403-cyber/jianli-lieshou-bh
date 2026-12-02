"""v56 回归测试：温馨提示弹窗、投递浏览器视窗开关、卡片失败原因。

无浏览器、无真实外发：浏览器调用全部 mock。
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bosshunter.config import load_config, save_config
from bosshunter.db import add_history, get_db, insert_job, update_job_greeting, update_job_status
from bosshunter.executor import sender
from bosshunter.executor.sender import (
    _adopt_chat_target,
    _find_same_company_sent_job,
    _handle_continue_chat_prompt,
    _send_greeting_once,
    _wait_for_chat_page,
    send_greetings,
)
from bosshunter.web.server import _deliver_paused_reason


def _job(job_id: str) -> dict:
    return {
        "id": job_id,
        "title": "仓库主管",
        "company": "Example",
        "salary": "4-6K",
        "city": "潮州",
        "experience": "1-3 years",
        "jd": "负责仓库日常管理",
        "hr_name": "HR",
        "hr_title": "负责人",
        "hr_active": "",
        "company_size": "",
        "company_industry": "",
        "url": "https://www.zhipin.com/job_detail/abc.html",
    }


class ContinueChatPromptTests(unittest.TestCase):
    """v57 图1：温馨提示弹窗不再点“沟通新职位”，只探测、见到了就跳过。"""

    def test_no_dialog_returns_not_clicked(self):
        with patch(
            "bosshunter.executor.sender.evaluate",
            return_value='{"success": true, "found": false}',
        ):
            result = _handle_continue_chat_prompt("target-1")
        self.assertTrue(result["success"])
        self.assertEqual(result["action"], "no_continue_prompt")
        self.assertFalse(result["clicked"])

    def test_dialog_found_returns_same_company_skip(self):
        with patch(
            "bosshunter.executor.sender.evaluate",
            return_value='{"success": true, "found": true}',
        ):
            result = _handle_continue_chat_prompt("target-1")
        self.assertFalse(result["success"])
        self.assertEqual(result["error"], "same_company_already_greeted")
        self.assertIn("跳过", result["history_detail"])
        self.assertTrue(result["skip_backoff"])

    def test_probe_failure_is_not_a_skip(self):
        # 页面没回话不能当成“已沟通过”——宁可继续走流程，也不凭一次失
        # 败就跳过一个本来能投的岗位。
        with patch("bosshunter.executor.sender.evaluate", return_value=None):
            result = _handle_continue_chat_prompt("target-1")
        self.assertTrue(result["success"])
        self.assertEqual(result["action"], "no_continue_prompt")


class BrowserVisibilityTests(unittest.TestCase):
    def test_adopt_minimizes_when_switch_off(self):
        with patch("bosshunter.executor.sender.close_tab") as close_tab, \
             patch("bosshunter.executor.sender.minimize_tab") as minimize_tab, \
             patch("bosshunter.executor.sender.activate_tab") as activate_tab:
            target = _adopt_chat_target(
                "job-target", {"target_id": "chat-target"}, show_browser=False
            )
        self.assertEqual(target, "chat-target")
        close_tab.assert_called_once_with("job-target")
        minimize_tab.assert_called_once_with("chat-target")
        activate_tab.assert_not_called()

    def test_adopt_activates_when_switch_on(self):
        with patch("bosshunter.executor.sender.close_tab"), \
             patch("bosshunter.executor.sender.minimize_tab") as minimize_tab, \
             patch("bosshunter.executor.sender.activate_tab") as activate_tab:
            target = _adopt_chat_target(
                "job-target", {"target_id": "chat-target"}, show_browser=True
            )
        self.assertEqual(target, "chat-target")
        activate_tab.assert_called_once_with("chat-target")
        minimize_tab.assert_not_called()

    def test_adopt_same_tab_touches_no_window(self):
        with patch("bosshunter.executor.sender.close_tab") as close_tab, \
             patch("bosshunter.executor.sender.minimize_tab") as minimize_tab, \
             patch("bosshunter.executor.sender.activate_tab") as activate_tab:
            target = _adopt_chat_target(
                "job-target", {"target_id": "job-target"}, show_browser=False
            )
        self.assertEqual(target, "job-target")
        close_tab.assert_not_called()
        minimize_tab.assert_not_called()
        activate_tab.assert_not_called()

    def _run_send_once(self, show_browser):
        job = _job("visibility-job")
        job["greeting"] = "您好，我对这个岗位很感兴趣。"
        throttle = {"browse_before_greet": False}
        if show_browser is not None:
            throttle["_show_delivery_browser"] = show_browser
        with patch("bosshunter.executor.sender.new_tab", return_value="job-target"), \
             patch("bosshunter.executor.sender.evaluate", return_value='{"success": true}'), \
             patch("bosshunter.executor.sender._click_chat_button", return_value={"success": True}), \
             patch("bosshunter.executor.sender._detect_greet_popup", return_value={"success": True, "popup": False}), \
             patch(
                 "bosshunter.executor.sender._wait_for_chat_page",
                 return_value={"success": True, "target_id": "chat-target", "opened_new_tab": True},
             ), \
             patch("bosshunter.executor.sender._message_delivery_state", side_effect=["missing", "missing", "delivered", "delivered"]), \
             patch(
                 "bosshunter.executor.sender._submit_chat_message_background",
                 return_value={"success": True, "action": "chat_submitted_background"},
             ), \
             patch("bosshunter.executor.sender._fill_chat_input", return_value={"success": True, "disabled": False}), \
             patch("bosshunter.executor.sender.click_at", return_value=True), \
             patch("bosshunter.executor.sender.close_tab"), \
             patch("bosshunter.executor.sender.minimize_tab") as minimize_tab, \
             patch("bosshunter.executor.sender.activate_tab") as activate_tab, \
             patch("bosshunter.executor.sender.time.sleep"):
            result, target_id = _send_greeting_once(
                job, "您好，我对这个岗位很感兴趣。", throttle
            )
        self.assertTrue(result["verified"])
        self.assertIsNone(target_id)
        return minimize_tab, activate_tab

    def test_send_minimizes_window_when_switch_off(self):
        minimize_tab, activate_tab = self._run_send_once(False)
        activate_tab.assert_not_called()
        minimized = [call.args[0] for call in minimize_tab.call_args_list]
        self.assertEqual(minimized, ["job-target", "chat-target"])

    def test_send_activates_window_when_switch_on(self):
        minimize_tab, activate_tab = self._run_send_once(True)
        minimize_tab.assert_not_called()
        activated = [call.args[0] for call in activate_tab.call_args_list]
        self.assertEqual(activated, ["job-target", "chat-target"])

    def test_send_minimizes_window_when_flag_missing(self):
        minimize_tab, activate_tab = self._run_send_once(None)
        activate_tab.assert_not_called()
        self.assertTrue(minimize_tab.called)

    def test_wait_for_chat_page_minimizes_new_chat_tab(self):
        with patch(
            "bosshunter.executor.sender.evaluate",
            # 岗位页本身还没跳聊天页（第二返回值不是 /web/geek/chat），
            # 匹配的是站点新开的聊天标签。
            side_effect=['{"success": true, "clicked": false}', "/web/geek/job_detail"],
        ), patch(
            "bosshunter.executor.sender.get_page_targets",
            return_value=[{"targetId": "chat-target", "url": "https://www.zhipin.com/web/geek/chat"}],
        ), patch(
            "bosshunter.executor.sender._chat_target_matches_job", return_value=True
        ), patch(
            "bosshunter.executor.sender.minimize_tab"
        ) as minimize_tab, patch(
            "bosshunter.executor.sender.activate_tab"
        ) as activate_tab, patch(
            "bosshunter.executor.sender._sleep_or_stop", return_value=False
        ), patch(
            "bosshunter.executor.sender._stop_requested", return_value=False
        ):
            result = _wait_for_chat_page(
                "job-target", None, attempts=3,
                job=_job("wait-job"), show_browser=False,
            )
        self.assertTrue(result["success"])
        self.assertTrue(result["opened_new_tab"])
        minimize_tab.assert_called_once_with("chat-target")
        activate_tab.assert_not_called()


class SendGreetingsFlagTests(unittest.TestCase):
    def _run_with_flag(self, show_browser):
        job = _job("flag-job")
        job["greeting"] = "您好，我对这个岗位很感兴趣。"
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "bosshunter.db"
            db = get_db(db_path)
            try:
                insert_job(db, job)
                update_job_status(db, job["id"], "ready")
                update_job_greeting(db, job["id"], job["greeting"])
            finally:
                db.close()
            captured: dict = {}

            def capture_dispatch(sent_job, greeting, throttle_config):
                captured.update(throttle_config)
                return {"success": True}, None

            config: dict = {"throttle": {"daily_limit": 10}}
            if show_browser is not None:
                config["ui"] = {"show_delivery_browser": show_browser}
            with patch("bosshunter.db.DB_PATH", db_path), \
                 patch("bosshunter.executor.sender._dispatch_send", side_effect=capture_dispatch):
                sent = send_greetings(config, force=True)
            self.assertEqual(sent, 1)
            return captured

    def test_flag_on_reaches_dispatch(self):
        captured = self._run_with_flag(True)
        self.assertIs(captured.get("_show_delivery_browser"), True)

    def test_flag_defaults_off_when_ui_missing(self):
        captured = self._run_with_flag(None)
        self.assertIs(captured.get("_show_delivery_browser"), False)


class PausedReasonTests(unittest.TestCase):
    def test_breaker_suspended_platform_named(self):
        reason = _deliver_paused_reason({"stop_reason": None}, ["boss"])
        self.assertEqual(
            reason, "BOSS 直聘连续失败触发了熔断，今天不再投，明天自动恢复"
        )

    def test_multiple_suspended_platforms_joined(self):
        reason = _deliver_paused_reason({"stop_reason": None}, ["boss", "zhilian"])
        self.assertIn("BOSS 直聘", reason)
        self.assertIn("智联招聘", reason)
        self.assertIn("熔断", reason)

    def test_stop_reason_used_when_no_breaker(self):
        self.assertEqual(
            _deliver_paused_reason({"stop_reason": "stopped"}, []), "任务已停下"
        )
        self.assertEqual(
            _deliver_paused_reason({"stop_reason": "consecutive_errors"}, []),
            "连续错误过多",
        )

    def test_empty_when_no_reason_known(self):
        self.assertEqual(_deliver_paused_reason({"stop_reason": None}, []), "")
        self.assertEqual(_deliver_paused_reason({}, []), "")


class SameCompanySkipTests(unittest.TestCase):
    """v57 图1：同一家公司已经投过别的岗位，默认跳过、不发招呼语。"""

    def _seed(self, db):
        first = _job("same-co-1")
        second = _job("same-co-2")
        second["title"] = "仓库管理员"
        second["url"] = "https://www.zhipin.com/job_detail/def.html"
        other = _job("other-co")
        other["company"] = "另一家公司"
        other["url"] = "https://www.zhipin.com/job_detail/ghi.html"
        for job in (first, second, other):
            insert_job(db, job)
            update_job_status(db, job["id"], "ready")
            update_job_greeting(db, job["id"], "您好，我对这个岗位很感兴趣。")
        return first, second, other

    def test_helper_finds_sent_job_of_same_company(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = get_db(Path(tmp) / "bosshunter.db")
            try:
                first, second, other = self._seed(db)
                update_job_status(db, first["id"], "sent")
                found = _find_same_company_sent_job(db, second)
                self.assertIsNotNone(found)
                self.assertEqual(found["id"], first["id"])
                self.assertIsNone(_find_same_company_sent_job(db, other))
                # 同一岗位本身不算“别的岗位”。
                self.assertIsNone(_find_same_company_sent_job(db, first))
            finally:
                db.close()

    def test_helper_matches_whitespace_variants_and_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = get_db(Path(tmp) / "bosshunter.db")
            try:
                first, second, other = self._seed(db)
                # 状态被人工改回 ready，但 history 里有 sent 记录，照样认。
                add_history(db, first["id"], "sent", "已发送")
                variant = dict(second)
                variant["company"] = " Example "
                found = _find_same_company_sent_job(db, variant)
                self.assertIsNotNone(found)
                self.assertEqual(found["id"], first["id"])
            finally:
                db.close()

    def test_loop_skips_second_job_of_same_company(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "bosshunter.db"
            db = get_db(db_path)
            try:
                first, second, other = self._seed(db)
            finally:
                db.close()

            dispatched: list = []

            def fake_dispatch(sent_job, greeting, throttle_config):
                dispatched.append(sent_job["id"])
                return {"success": True}, None

            config: dict = {"throttle": {"daily_limit": 10}}
            with patch("bosshunter.db.DB_PATH", db_path), \
                 patch("bosshunter.executor.sender._dispatch_send", side_effect=fake_dispatch):
                sent = send_greetings(config, force=True)
            report = config.get("_workbench_send_report", {})
            # 三个岗位：第一家先投出去，第二家同公司跳过，另一家公司正常投。
            self.assertEqual(sent, 2)
            self.assertEqual(len(dispatched), 2)
            self.assertEqual(report.get("same_company_skipped"), 1)
            self.assertEqual(report.get("failed_count"), 0)
            db = get_db(db_path)
            try:
                skipped = db.execute(
                    "SELECT status FROM jobs WHERE id = ?", (second["id"],)
                ).fetchone()
                # 跳过不是失败：岗位状态不动，下轮还跳过，不进失败重试。
                self.assertEqual(skipped["status"], "ready")
            finally:
                db.close()

    def test_send_once_short_circuits_on_continue_prompt(self):
        job = _job("prompt-skip-job")
        job["greeting"] = "您好，我对这个岗位很感兴趣。"
        throttle = {"browse_before_greet": False, "_show_delivery_browser": False}
        skip_result = {
            "success": False,
            "error": "same_company_already_greeted",
            "history_detail": "这家公司已沟通过其他岗位，跳过",
            "skip_backoff": True,
        }
        with patch("bosshunter.executor.sender.new_tab", return_value="job-target"), \
             patch("bosshunter.executor.sender.evaluate", return_value='{"success": true}'), \
             patch("bosshunter.executor.sender._click_chat_button", return_value={"success": True}), \
             patch("bosshunter.executor.sender._detect_greet_popup", return_value={"success": True, "popup": False}), \
             patch("bosshunter.executor.sender._wait_for_chat_page", return_value=skip_result), \
             patch("bosshunter.executor.sender.close_tab") as close_tab, \
             patch("bosshunter.executor.sender.time.sleep"):
            result, target_id = _send_greeting_once(
                job, "您好，我对这个岗位很感兴趣。", throttle
            )
        self.assertEqual(result["error"], "same_company_already_greeted")
        self.assertIsNone(target_id)
        # 撞上提示就关掉岗位页走人，不走真实点击兜底重试。
        close_tab.assert_called_once_with("job-target")


class ShowBrowserConfigTests(unittest.TestCase):
    def test_default_is_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = load_config(Path(tmp) / "config.yaml")
        self.assertIs(config["ui"]["show_delivery_browser"], False)

    def test_on_round_trips_through_save_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            save_config({"ui": {"show_delivery_browser": True}}, path)
            self.assertIs(load_config(path)["ui"]["show_delivery_browser"], True)


if __name__ == "__main__":
    unittest.main()
