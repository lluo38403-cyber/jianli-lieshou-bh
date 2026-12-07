"""熔断计数器：只认当天的真实连续投递失败（v67）。

登录态变化不再碰熔断（见 test_platform_login_state.py）；这里只测
投递失败计数本身：阈值、成功清零、跨天清零、过期挂起清零。
"""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bosshunter.db import (
    breaker_is_suspended,
    breaker_record_failure,
    breaker_record_success,
    breaker_suspended_platforms,
    get_db,
)


def _fresh_db(testcase):
    tmp = tempfile.TemporaryDirectory()
    testcase.addCleanup(tmp.cleanup)
    return get_db(Path(tmp.name) / "bosshunter.db")


def _utc(days_ago=0):
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )


class CircuitBreakerTests(unittest.TestCase):
    def test_fresh_install_with_zero_failures_is_not_suspended(self):
        db = _fresh_db(self)
        try:
            self.assertFalse(breaker_is_suspended(db, "boss"))
            self.assertEqual(breaker_suspended_platforms(db), [])
        finally:
            db.close()

    def test_single_failure_is_not_consecutive_failure(self):
        db = _fresh_db(self)
        try:
            self.assertFalse(breaker_record_failure(db, "boss", max_failures=3))
            self.assertFalse(breaker_is_suspended(db, "boss"))
        finally:
            db.close()

    def test_three_consecutive_failures_suspend_until_end_of_today(self):
        db = _fresh_db(self)
        try:
            self.assertFalse(breaker_record_failure(db, "boss", max_failures=3))
            self.assertFalse(breaker_record_failure(db, "boss", max_failures=3))
            self.assertTrue(breaker_record_failure(db, "boss", max_failures=3))
            self.assertTrue(breaker_is_suspended(db, "boss"))
            self.assertEqual(breaker_suspended_platforms(db), ["boss"])
            self.assertFalse(breaker_is_suspended(db, "zhilian"))
        finally:
            db.close()

    def test_success_resets_consecutive_failures(self):
        db = _fresh_db(self)
        try:
            breaker_record_failure(db, "boss", max_failures=3)
            breaker_record_failure(db, "boss", max_failures=3)
            breaker_record_success(db, "boss")
            self.assertFalse(breaker_record_failure(db, "boss", max_failures=3))
            self.assertFalse(breaker_is_suspended(db, "boss"))
            failures = db.execute(
                "SELECT consecutive_failures FROM platform_breakers WHERE platform = ?",
                ("boss",),
            ).fetchone()["consecutive_failures"]
            self.assertEqual(failures, 1)
        finally:
            db.close()

    def test_stale_counter_from_yesterday_does_not_carry_into_today(self):
        # 昨天攒了 2 次失败、没挂起；今天第一次失败不能直接凑够 3 次就熔断。
        db = _fresh_db(self)
        try:
            db.execute(
                "INSERT INTO platform_breakers "
                "(platform, consecutive_failures, suspended_until, updated_at) "
                "VALUES (?, 2, NULL, ?)",
                ("boss", _utc(days_ago=1)),
            )
            db.commit()
            self.assertFalse(breaker_record_failure(db, "boss", max_failures=3))
            self.assertFalse(breaker_is_suspended(db, "boss"))
            failures = db.execute(
                "SELECT consecutive_failures FROM platform_breakers WHERE platform = ?",
                ("boss",),
            ).fetchone()["consecutive_failures"]
            self.assertEqual(failures, 1)
        finally:
            db.close()

    def test_expired_suspension_does_not_carry_into_today(self):
        # 昨天的挂起已过期；今天第一次失败从 0 开始计，不直接续挂。
        db = _fresh_db(self)
        try:
            expired = (datetime.now() - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
            db.execute(
                "INSERT INTO platform_breakers "
                "(platform, consecutive_failures, suspended_until, updated_at) "
                "VALUES (?, 3, ?, ?)",
                ("boss", expired, _utc(days_ago=1)),
            )
            db.commit()
            self.assertFalse(breaker_is_suspended(db, "boss"))
            self.assertFalse(breaker_record_failure(db, "boss", max_failures=3))
            self.assertFalse(breaker_is_suspended(db, "boss"))
            failures = db.execute(
                "SELECT consecutive_failures FROM platform_breakers WHERE platform = ?",
                ("boss",),
            ).fetchone()["consecutive_failures"]
            self.assertEqual(failures, 1)
        finally:
            db.close()

    def test_same_day_failures_still_accumulate(self):
        # 当天的计数不受跨天清零影响：今天 2 次 + 今天第 3 次 = 熔断。
        db = _fresh_db(self)
        try:
            db.execute(
                "INSERT INTO platform_breakers "
                "(platform, consecutive_failures, suspended_until, updated_at) "
                "VALUES (?, 2, NULL, ?)",
                ("boss", _utc(days_ago=0)),
            )
            db.commit()
            self.assertTrue(breaker_record_failure(db, "boss", max_failures=3))
            self.assertTrue(breaker_is_suspended(db, "boss"))
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
