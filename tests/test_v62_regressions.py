"""v62 回归测试：投出时间 sent_at、额度分流、打招呼回落标记。

覆盖的边界（任务书点名要的）：
- 跨天后计数清零（本地自然日，不是 UTC 日）
- 失败/跳过/重复不计入当日已投
- 今日已投出与总数一致（sent_today = count_sent_today，去重）
- 投出日期筛选按投出时间算（不是采集时间 created_at）
- 打招呼回落被标记且不计入已生成
- token 为空报配置错（见 test_relay_client.py）
- 开关重开后可重新生成（regenerate-existing 端点只挑已有文案、未人工确认的岗位）
"""

import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from bosshunter.ai import greeter
from bosshunter.ai.credentials import AIRequestError
from bosshunter.db import (
    add_history,
    count_bot_sent_today,
    count_bot_sent_today_by_platform,
    count_sent_today,
    count_sent_today_by_platform,
    get_daily_activity,
    get_db,
    insert_job,
    mark_external_jobs_sent,
    mark_job_sent,
    update_job_greeting,
    update_job_status,
)
from bosshunter.executor import sender
from bosshunter.executor.sender import send_greetings
from bosshunter.web import server

FIXED = "您好，我想了解这个岗位。方便聊聊吗？"
AI_TEXT = "您好，我看到贵公司在招内容运营，我做过三年内容运营，熟悉用户增长，期待进一步沟通，谢谢！"


def _job(job_id, company="示例公司", platform="boss"):
    return {
        "id": job_id,
        "title": "内容运营",
        "company": company,
        "salary": "16-25K",
        "city": "上海",
        "jd": "内容运营",
        "source_platform": platform,
    }


def _utc_text(local_dt):
    """Local datetime -> UTC 'YYYY-MM-DD HH:MM:SS' text (SQLite storage)."""
    offset = datetime.now().astimezone().utcoffset() or timedelta(0)
    return (local_dt - offset).strftime("%Y-%m-%d %H:%M:%S")


def _local_today_at(hour):
    return datetime.now().astimezone().replace(hour=hour, minute=0, second=0, microsecond=0)


def _local_yesterday_at(hour):
    return _local_today_at(hour) - timedelta(days=1)


def _seed_ready(db, job_id, company=None, platform="boss"):
    insert_job(db, _job(job_id, company or f"公司-{job_id}", platform))
    update_job_status(db, job_id, "ready")
    update_job_greeting(db, job_id, "您好，我对这个岗位很感兴趣。")


# ---------------------------------------------------------------------------
# 1. sent_at：迁移回填 + 写入口 + 只 stamp 一次
# ---------------------------------------------------------------------------

def test_sent_at_backfill_uses_earliest_send_history(tmp_path):
    db_path = tmp_path / "jobs.db"
    db = get_db(db_path)
    insert_job(db, _job("old-sent"))
    update_job_status(db, "old-sent", "sent")
    # 手动标记在前、自动投递在后：回填取最早一条。
    db.execute(
        "INSERT INTO history (job_id, action, created_at) VALUES (?, 'manual_sent', ?)",
        ("old-sent", _utc_text(_local_yesterday_at(10))),
    )
    db.execute(
        "INSERT INTO history (job_id, action, created_at) VALUES (?, 'sent', ?)",
        ("old-sent", _utc_text(_local_today_at(9))),
    )
    db.commit()
    db.close()
    # 重开库触发迁移回填。
    db = get_db(db_path)
    row = db.execute("SELECT sent_at FROM jobs WHERE id = 'old-sent'").fetchone()
    assert row["sent_at"] == _utc_text(_local_yesterday_at(10))
    db.close()


def test_mark_job_sent_stamps_once(tmp_path):
    db = get_db(tmp_path / "jobs.db")
    insert_job(db, _job("j1"))
    first = _utc_text(_local_yesterday_at(10))
    db.execute("UPDATE jobs SET sent_at = ? WHERE id = 'j1'", (first,))
    db.commit()
    mark_job_sent(db, "j1")
    row = db.execute("SELECT sent_at FROM jobs WHERE id = 'j1'").fetchone()
    assert row["sent_at"] == first, "重发/改状态不能把原始投出时间往后挪"
    db.close()


def test_manual_mark_sets_sent_at(tmp_path):
    db = get_db(tmp_path / "jobs.db")
    insert_job(db, _job("zl-1", platform="zhilian"))
    update_job_status(db, "zl-1", "ready")
    result = mark_external_jobs_sent(db, ["zl-1"], confirmed=True)
    assert result["affected_count"] == 1
    row = db.execute("SELECT sent_at, status FROM jobs WHERE id = 'zl-1'").fetchone()
    assert row["status"] == "sent"
    assert row["sent_at"], "手动标记也要写 sent_at，否则今日已投出会漏掉它"
    db.close()


# ---------------------------------------------------------------------------
# 2. count_sent_today：去重、手动标记计入、回收站排除、跨天清零
# ---------------------------------------------------------------------------

def test_count_sent_today_distinct_manual_and_deleted(tmp_path):
    db = get_db(tmp_path / "jobs.db")
    insert_job(db, _job("dup"))
    update_job_status(db, "dup", "sent")
    add_history(db, "dup", "sent", "第一次")
    add_history(db, "dup", "sent", "重试又记了一次")
    insert_job(db, _job("manual", platform="zhilian"))
    update_job_status(db, "manual", "sent")
    add_history(db, "manual", "manual_sent", "用户手动标记")
    insert_job(db, _job("gone"))
    update_job_status(db, "gone", "sent")
    add_history(db, "gone", "sent", "已进回收站")
    db.execute("UPDATE jobs SET deleted_at = CURRENT_TIMESTAMP WHERE id = 'gone'")
    db.commit()
    assert count_sent_today(db) == 2, "同一岗位重复记两条只算 1 个；手动标记算；回收站不算"
    assert count_sent_today_by_platform(db, "boss") == 1
    assert count_sent_today_by_platform(db, "zhilian") == 1
    # 额度口径只算机器人自己投出的：手动标记是真实投递（展示口径算），
    # 但不占机器人额度——用户在 BOSS 里自己投的，不能把机器人 cap 吃掉。
    assert count_bot_sent_today(db) == 1, "手动标记不占额度；回收站不算"
    assert count_bot_sent_today_by_platform(db, "boss") == 1
    assert count_bot_sent_today_by_platform(db, "zhilian") == 0
    db.close()


def test_count_sent_today_clears_across_local_midnight(tmp_path):
    db = get_db(tmp_path / "jobs.db")
    insert_job(db, _job("yesterday"))
    update_job_status(db, "yesterday", "sent")
    db.execute(
        "INSERT INTO history (job_id, action, created_at) VALUES (?, 'sent', ?)",
        ("yesterday", _utc_text(_local_yesterday_at(23))),
    )
    insert_job(db, _job("today"))
    update_job_status(db, "today", "sent")
    db.execute(
        "INSERT INTO history (job_id, action, created_at) VALUES (?, 'sent', ?)",
        ("today", _utc_text(_local_today_at(1))),
    )
    db.commit()
    assert count_sent_today(db) == 1, "昨天 23 点本地发的不算今天；跨天后计数清零"
    db.close()


def test_daily_activity_groups_by_local_day(tmp_path):
    db = get_db(tmp_path / "jobs.db")
    insert_job(db, _job("y1"))
    db.execute(
        "INSERT INTO history (job_id, action, created_at) VALUES (?, 'sent', ?)",
        ("y1", _utc_text(_local_yesterday_at(23))),
    )
    db.commit()
    rows = get_daily_activity(db, days=2)
    days = {row["day"] for row in rows}
    yesterday_local = _local_yesterday_at(23).strftime("%Y-%m-%d")
    assert yesterday_local in days, f"按本地日分组，昨天应为 {yesterday_local}，实际 {days}"
    db.close()


# ---------------------------------------------------------------------------
# 3. 投出日期筛选：按 sent_at，不按 created_at；30d 白名单；sent_today
# ---------------------------------------------------------------------------

class SentDateFilterTests(unittest.TestCase):
    def setUp(self):
        self.original_base_dir = server.BASE_DIR

    def tearDown(self):
        server.set_base_dir(self.original_base_dir)

    def _request(self, path):
        path_info, _, query_string = path.partition("?")
        status_headers = {}

        def start_response(status, headers, exc_info=None):
            status_headers["status"] = status

        environ = {
            "REMOTE_ADDR": "127.0.0.1",
            "REQUEST_METHOD": "GET",
            "PATH_INFO": path_info,
            "QUERY_STRING": query_string,
            "SERVER_NAME": "127.0.0.1",
            "SERVER_PORT": "8686",
            "wsgi.version": (1, 0),
            "wsgi.url_scheme": "http",
            "wsgi.input": io.BytesIO(b""),
            "wsgi.errors": io.StringIO(),
            "wsgi.multithread": False,
            "wsgi.multiprocess": False,
            "wsgi.run_once": False,
        }
        body = b"".join(
            chunk if isinstance(chunk, bytes) else chunk.encode("utf-8")
            for chunk in server.app(environ, start_response)
        )
        return status_headers["status"], json.loads(body)

    def test_applied_filter_uses_sent_at_not_created_at(self):
        with tempfile.TemporaryDirectory() as tmp:
            base_dir = Path(tmp)
            db = get_db(base_dir / "data" / "bosshunter.db")
            try:
                # 5 天前采集、今天才投出：按投出时间筛 today 必须命中，
                # 按采集时间筛就漏掉——这就是旧口径的错。
                insert_job(db, _job("sent-today"))
                db.execute(
                    "UPDATE jobs SET created_at = ? WHERE id = 'sent-today'",
                    (_utc_text(_local_today_at(0) - timedelta(days=5)),),
                )
                update_job_status(db, "sent-today", "sent")
                db.execute(
                    "UPDATE jobs SET sent_at = ? WHERE id = 'sent-today'",
                    (_utc_text(_local_today_at(9)),),
                )
                # history 行也要写同一时刻（生产上投递成功时两处同刻写入）；
                # add_history 会盖 CURRENT_TIMESTAMP，这里必须显式写时间。
                db.execute(
                    "INSERT INTO history (job_id, action, created_at) VALUES (?, 'sent', ?)",
                    ("sent-today", _utc_text(_local_today_at(9))),
                )
                # 昨天投出的：today 不应命中。
                insert_job(db, _job("sent-yesterday"))
                update_job_status(db, "sent-yesterday", "sent")
                db.execute(
                    "UPDATE jobs SET sent_at = ? WHERE id = 'sent-yesterday'",
                    (_utc_text(_local_yesterday_at(10)),),
                )
                db.execute(
                    "INSERT INTO history (job_id, action, created_at) VALUES (?, 'sent', ?)",
                    ("sent-yesterday", _utc_text(_local_yesterday_at(10))),
                )
                # raw UPDATE 必须显式提交：db.close() 会回滚未提交的写操作。
                db.commit()
            finally:
                db.close()
            server.set_base_dir(base_dir)

            status, payload = self._request(
                "/api/jobs/search?applied_only=1&created_within=today&limit=15&offset=0"
            )
            assert status.startswith("200"), payload
            assert [job["id"] for job in payload["items"]] == ["sent-today"]
            assert payload["sent_today"] == 1, "今日已投出与总数一致：今天只投了 1 个"
            assert payload["all_total"] == 2, "all_total 保持原样（未过滤总数）"
            # 30d 白名单：昨天投出的也在 30 天内。
            status, payload = self._request(
                "/api/jobs/search?applied_only=1&created_within=30d&limit=15&offset=0"
            )
            assert status.startswith("200"), payload
            assert {job["id"] for job in payload["items"]} == {"sent-today", "sent-yesterday"}
            # 非法值仍 400。
            status, payload = self._request(
                "/api/jobs/search?applied_only=1&created_within=90d&limit=15&offset=0"
            )
            assert status.startswith("400"), payload
            # 找工作页仍按采集时间筛：今天采集的 ready 岗位才命中 today。
            status, payload = self._request(
                "/api/jobs/search?created_within=today&limit=15&offset=0"
            )
            assert status.startswith("200"), payload
            assert payload["items"] == []

    def test_regenerate_existing_only_picks_unreviewed_with_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            base_dir = Path(tmp)
            db = get_db(base_dir / "data" / "bosshunter.db")
            try:
                insert_job(db, _job("has-text"))
                update_job_status(db, "has-text", "ready")
                update_job_greeting(db, "has-text", "旧固定文案")
                insert_job(db, _job("reviewed"))
                update_job_status(db, "reviewed", "ready")
                update_job_greeting(db, "reviewed", "人工确认过的文案")
                db.execute(
                    "UPDATE jobs SET greeting_reviewed_at = CURRENT_TIMESTAMP WHERE id = 'reviewed'"
                )
                insert_job(db, _job("no-text"))
                update_job_status(db, "no-text", "ready")
                db.commit()
            finally:
                db.close()
            server.set_base_dir(base_dir)
            with patch.object(server.task_runner, "start", return_value={"id": "t1"}) as start:
                status, payload = self._post("/api/workbench/greetings/regenerate-existing")
            assert status.startswith("200"), payload
            assert payload["count"] == 1, "只挑已有文案、未人工确认的 1 个"
            started = start.call_args[0][1]
            assert started["_workbench_regenerate"] is True
            assert started["_workbench_job_ids"] == ["has-text"]

    def _post(self, path):
        status_headers = {}

        def start_response(status, headers, exc_info=None):
            status_headers["status"] = status

        environ = {
            "REMOTE_ADDR": "127.0.0.1",
            "REQUEST_METHOD": "POST",
            "PATH_INFO": path,
            "QUERY_STRING": "",
            "SERVER_NAME": "127.0.0.1",
            "SERVER_PORT": "8686",
            "wsgi.version": (1, 0),
            "wsgi.url_scheme": "http",
            "wsgi.input": io.BytesIO(b"{}"),
            "wsgi.errors": io.StringIO(),
            "wsgi.multithread": False,
            "wsgi.multiprocess": False,
            "wsgi.run_once": False,
            "CONTENT_LENGTH": "2",
            "CONTENT_TYPE": "application/json",
        }
        body = b"".join(
            chunk if isinstance(chunk, bytes) else chunk.encode("utf-8")
            for chunk in server.app(environ, start_response)
        )
        return status_headers["status"], json.loads(body)


# ---------------------------------------------------------------------------
# 4. 额度分流：全局 vs 单平台；跳过不耗名额；中途停下单独记
# ---------------------------------------------------------------------------

def _send_config(**throttle):
    base = {"daily_cap": 10, "daily_cap_enabled": True, "interval_min": 0, "interval_max": 0}
    base.update(throttle)
    return {"profile": {"ai_greeting_enabled": False, "fixed_greeting": FIXED}, "throttle": base}


def test_platform_quota_split_from_global_and_skips_do_not_consume(tmp_path):
    db_path = tmp_path / "jobs.db"
    db = get_db(db_path)
    try:
        for job_id in ("b1", "b2", "b3"):
            _seed_ready(db, job_id, platform="boss")
    finally:
        db.close()

    dispatched = []

    def capture_dispatch(job, greeting, throttle_config):
        dispatched.append(job["id"])
        return {"success": True}, None

    config = _send_config(daily_limit_per_platform={"boss": 1, "zhilian": 80, "51job": 80, "liepin": 80})
    with patch("bosshunter.db.DB_PATH", db_path), patch.object(
        sender, "_dispatch_send", side_effect=capture_dispatch
    ), patch.object(sender.RequestThrottle, "wait", return_value=False):
        sent = send_greetings(config, force=True, db_path=db_path)
    report = config["_workbench_send_report"]
    assert sent == 1
    assert dispatched == ["b1"], "单平台上限 1：只发 1 个，其余 2 个在循环内被截"
    assert report["quota_deferred_platform"] == 2
    assert report["quota_deferred_global"] == 0
    assert report["stop_reason"] == "daily_platform_limit"
    assert report["quota_platform"] == "boss"
    assert report["quota_platform_limit"] == 1
    assert report["not_attempted_count"] == 0
    db = get_db(db_path)
    try:
        row = db.execute("SELECT sent_at FROM jobs WHERE id = 'b1'").fetchone()
        assert row["sent_at"], "投递成功要写 sent_at"
        assert count_sent_today(db) == 1
    finally:
        db.close()


def test_global_quota_split_and_mid_run_stop_counts_not_attempted(tmp_path):
    db_path = tmp_path / "jobs.db"
    db = get_db(db_path)
    try:
        for job_id in ("g1", "g2", "g3"):
            _seed_ready(db, job_id, platform="boss")
    finally:
        db.close()

    # 全局上限 1：切片只截全局，另 2 个记全局、不进循环。
    config = _send_config(daily_cap=1)
    with patch("bosshunter.db.DB_PATH", db_path), patch.object(
        sender, "_dispatch_send", return_value=({"success": True}, None)
    ), patch.object(sender.RequestThrottle, "wait", return_value=False):
        sent = send_greetings(config, force=True, db_path=db_path)
    report = config["_workbench_send_report"]
    assert sent == 1
    assert report["quota_deferred_global"] == 2
    assert report["quota_deferred_platform"] == 0
    assert report["stop_reason"] == "daily_limit"
    assert report["not_attempted_count"] == 0, "切片截掉的不算未轮到"

    # 中途停下：发完第 1 个就停，剩下 2 个单独记未轮到。
    # 用新库：第一段被全局上限截掉、仍是 ready 的 g2/g3 不能混进来。
    db_path = tmp_path / "jobs2.db"
    db = get_db(db_path)
    try:
        for job_id in ("s1", "s2", "s3"):
            _seed_ready(db, job_id, platform="zhilian")
    finally:
        db.close()
    from threading import Event

    stop_event = Event()
    dispatched = []

    def stop_after_first(job, greeting, throttle_config):
        dispatched.append(job["id"])
        stop_event.set()
        return {"success": True}, None

    config = _send_config(daily_cap=10)
    config["_workbench_stop_event"] = stop_event
    with patch("bosshunter.db.DB_PATH", db_path), patch.object(
        sender, "_dispatch_send", side_effect=stop_after_first
    ), patch.object(sender.RequestThrottle, "wait", return_value=False):
        sent = send_greetings(config, force=True, db_path=db_path)
    report = config["_workbench_send_report"]
    assert sent == 1
    assert report["not_attempted_count"] == 2, "停下后没轮到的 2 个要单独记，不混进残差桶"
    assert report["quota_deferred_count"] == 0


# ---------------------------------------------------------------------------
# 5. 打招呼回落：标记来源、不计入已生成
# ---------------------------------------------------------------------------

def _greet_config(service="relay"):
    return {
        "profile": {"ai_greeting_enabled": True, "fixed_greeting": FIXED},
        "ai": {"service": service, "greeting_style_suggestions": False},
    }


def test_ai_failure_falls_back_marked_and_not_counted_as_generated(tmp_path):
    db_path = tmp_path / "jobs.db"
    db = get_db(db_path)
    try:
        insert_job(db, _job("fb-1"))
        update_job_status(db, "fb-1", "approved")
    finally:
        db.close()
    config = _greet_config("relay")
    with (
        patch.object(greeter, "_get_resume_summary", return_value="真实简历：三年内容运营"),
        patch.object(
            greeter, "_call_claude",
            side_effect=AIRequestError("relay_upstream", "中转上游失败", 502),
        ),
    ):
        count = greeter.generate_greetings(config, job_ids=["fb-1"], db_path=db_path)
    report = config["_workbench_greeting_report"]
    assert count == 1, "回落文案照常备好可发，返回值是已备好总数"
    assert report["generated_count"] == 0, "回落文案不再算进 generated_count"
    assert report["fallback_count"] == 1
    db = get_db(db_path)
    try:
        row = db.execute(
            "SELECT greeting, greeting_source FROM jobs WHERE id = 'fb-1'"
        ).fetchone()
        assert row["greeting"] == FIXED
        assert row["greeting_source"] == "fixed_fallback"
    finally:
        db.close()


def test_ai_success_marked_ai_and_counted(tmp_path):
    db_path = tmp_path / "jobs.db"
    db = get_db(db_path)
    try:
        insert_job(db, _job("ai-1"))
        update_job_status(db, "ai-1", "approved")
    finally:
        db.close()
    config = _greet_config("relay")
    with (
        patch.object(greeter, "_get_resume_summary", return_value="真实简历：三年内容运营"),
        patch.object(greeter, "_call_claude", return_value=AI_TEXT),
    ):
        count = greeter.generate_greetings(config, job_ids=["ai-1"], db_path=db_path)
    report = config["_workbench_greeting_report"]
    assert count == 1
    assert report["fallback_count"] == 0
    db = get_db(db_path)
    try:
        row = db.execute(
            "SELECT greeting, greeting_source FROM jobs WHERE id = 'ai-1'"
        ).fetchone()
        assert row["greeting"] == AI_TEXT
        assert row["greeting_source"] == "ai"
    finally:
        db.close()


def test_no_resume_falls_back_marked_no_resume(tmp_path):
    db_path = tmp_path / "jobs.db"
    db = get_db(db_path)
    try:
        insert_job(db, _job("nr-1"))
        update_job_status(db, "nr-1", "approved")
    finally:
        db.close()
    config = _greet_config("relay")
    with patch.object(greeter, "_get_resume_summary", return_value=""):
        count = greeter.generate_greetings(config, job_ids=["nr-1"], db_path=db_path)
    report = config["_workbench_greeting_report"]
    assert count == 1
    assert report["generated_count"] == 0
    assert report["fallback_count"] == 1
    db = get_db(db_path)
    try:
        row = db.execute(
            "SELECT greeting_source FROM jobs WHERE id = 'nr-1'"
        ).fetchone()
        assert row["greeting_source"] == "no_resume"
    finally:
        db.close()


def test_switch_off_fixed_greeting_marked_fixed(tmp_path):
    db_path = tmp_path / "jobs.db"
    db = get_db(db_path)
    try:
        insert_job(db, _job("off-1"))
        update_job_status(db, "off-1", "approved")
    finally:
        db.close()
    config = {
        "profile": {"ai_greeting_enabled": False, "fixed_greeting": FIXED},
        "ai": {"service": "relay", "greeting_style_suggestions": False},
    }
    count = greeter.generate_greetings(config, job_ids=["off-1"], db_path=db_path)
    assert count == 1, "开关关着的固定文案照常备好；AI 计数为 0 见 report"
    assert config["_workbench_greeting_report"]["generated_count"] == 0
    assert config["_workbench_greeting_report"]["fallback_count"] == 1
    db = get_db(db_path)
    try:
        row = db.execute(
            "SELECT greeting_source FROM jobs WHERE id = 'off-1'"
        ).fetchone()
        assert row["greeting_source"] == "fixed"
    finally:
        db.close()
