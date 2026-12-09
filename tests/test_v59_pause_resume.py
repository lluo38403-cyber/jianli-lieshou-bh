"""v59 图1/图2/图3 后端单测：去重归一、暂停快照比对、打招呼重读、浏览器显隐。"""

import sys
import time
from pathlib import Path
from threading import Event
from unittest.mock import MagicMock, patch

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from bosshunter.ai.prefilter import normalize_role_picks  # noqa: E402
from bosshunter.db import get_db, insert_job  # noqa: E402
from bosshunter.executor import sender as sender_mod  # noqa: E402
from bosshunter.web import server as server_mod  # noqa: E402
from bosshunter.web.tasks import WorkbenchTaskRunner  # noqa: E402
import bosshunter.browser as browser_mod  # noqa: E402


# ---------------------------------------------------------------------------
# 图1：方向标签 / 关键词去重归一
# ---------------------------------------------------------------------------

def test_normalize_role_keywords_dedupes_labels_and_keywords():
    data = {
        "search": {
            "role_picks": [
                {"label": "国内电商运营", "keywords": ["淘宝运营"]},
                {"label": "国内电商运营", "keywords": ["天猫运营"]},
                {"label": "仓库管理员", "keywords": ["仓库文员"]},
            ],
            "keywords": ["国内电商运营", "仓库文员", "仓库文员", "物流专员"],
        },
        "platforms": {
            "boss": {"search": {"keywords": ["国内电商运营", "跨境电商运营", "跨境电商运营"]}},
        },
    }
    server_mod._normalize_role_keywords(data)
    assert [p["label"] for p in data["search"]["role_picks"]] == ["国内电商运营", "仓库管理员"]
    # 方向同名的从关键词里删掉、自己重复的只留一颗。
    assert data["search"]["keywords"] == ["仓库文员", "物流专员"]
    assert data["platforms"]["boss"]["search"]["keywords"] == ["跨境电商运营"]


def test_normalize_role_picks_dedupes_by_label():
    picks = normalize_role_picks({
        "search": {"role_picks": [
            {"label": "国内电商运营", "keywords": ["淘宝运营"]},
            {"label": "国内电商运营", "keywords": ["天猫运营"]},
            {"label": "仓库管理员", "keywords": ["仓库文员"]},
        ]},
    })
    assert [p["label"] for p in picks] == ["国内电商运营", "仓库管理员"]


# ---------------------------------------------------------------------------
# 图2/图3：暂停快照、比对、分类
# ---------------------------------------------------------------------------

def _config(**overrides):
    base = {
        "profile": {"ai_greeting_enabled": False, "fixed_greeting": "你好", "greeting_preference": "正式"},
        "ai": {"greeting_style_suggestions": "", "greeting_max_tokens": 200, "greeting_max_attempts": 3, "greeting_review_threshold": 60},
        "throttle": {"daily_limit": 100, "interval_min": 60},
        "search": {"keywords": ["运营"], "cities": ["上海"], "role_picks": []},
        "platforms": {"boss": {"search": {"keywords": ["运营"]}}},
        "scoring": {"threshold": 60},
        "collection": {"max_pages": 5},
        "monitor": {"interval_seconds": 300},
    }
    for section, fields in overrides.items():
        base.setdefault(section, {}).update(fields)
    return base


def test_pause_snapshot_diff_detects_only_watched_changes():
    before = server_mod._snapshot_execution_config(_config())
    after = server_mod._snapshot_execution_config(_config(profile={"ai_greeting_enabled": True}))
    changes = server_mod._diff_execution_config(before, after)
    assert [c["path"] for c in changes] == ["profile.ai_greeting_enabled"]
    assert changes[0]["label"] == "智能定制打招呼"
    assert server_mod._diff_execution_config(before, server_mod._snapshot_execution_config(_config())) == []


def test_pause_classify_deliver_greeting_is_hot_keywords_irrelevant():
    before = server_mod._snapshot_execution_config(_config())
    after = server_mod._snapshot_execution_config(_config(
        profile={"ai_greeting_enabled": True}, search={"keywords": ["客服"]},
    ))
    changes = server_mod._diff_execution_config(before, after)
    hot, blocking = server_mod._classify_pause_changes("deliver", "delivering", changes)
    assert [c["path"] for c in hot] == ["profile.ai_greeting_enabled"]
    # 投递阶段改关键词不影响本批：既不热生效、也不拦继续，直接忽略。
    assert blocking == []


def test_pause_classify_collect_keywords_block_search_change():
    before = server_mod._snapshot_execution_config(_config())
    after = server_mod._snapshot_execution_config(_config(search={"keywords": ["客服"]}))
    changes = server_mod._diff_execution_config(before, after)
    hot, blocking = server_mod._classify_pause_changes("collect", "collecting", changes)
    assert hot == []
    assert [c["path"] for c in blocking] == ["search.keywords"]


def test_pause_classify_full_collecting_blocks_search_but_greeting_hot():
    before = server_mod._snapshot_execution_config(_config())
    after = server_mod._snapshot_execution_config(_config(
        profile={"ai_greeting_enabled": True}, search={"keywords": ["客服"]},
    ))
    changes = server_mod._diff_execution_config(before, after)
    hot, blocking = server_mod._classify_pause_changes("full", "collecting", changes)
    assert [c["path"] for c in hot] == ["profile.ai_greeting_enabled"]
    assert [c["path"] for c in blocking] == ["search.keywords"]


def test_pause_classify_monitor_blocks_monitor_change():
    before = server_mod._snapshot_execution_config(_config())
    after = server_mod._snapshot_execution_config(_config(monitor={"interval_seconds": 60}))
    changes = server_mod._diff_execution_config(before, after)
    _, blocking = server_mod._classify_pause_changes("monitor", "monitoring", changes)
    assert [c["path"] for c in blocking] == ["monitor"]


# ---------------------------------------------------------------------------
# 图2/图3：打招呼设置重读 + 重生成判定
# ---------------------------------------------------------------------------

def test_refresh_greeting_settings_reads_saved_file(tmp_path):
    # 真实任务里的 config 是 load_config 补全过的（字段都在）；只改
    # 几个值，模拟暂停期间用户在设置页改的。
    from bosshunter.config import load_config

    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump({
        "profile": {"ai_greeting_enabled": True, "fixed_greeting": "新文案", "greeting_preference": "活泼"},
        "ai": {"greeting_max_tokens": 99},
    }), encoding="utf-8")
    config = load_config(config_path)
    config["_workbench_config_path"] = str(config_path)
    config["profile"]["ai_greeting_enabled"] = False
    config["profile"]["fixed_greeting"] = "旧文案"
    config["profile"]["greeting_preference"] = "正式"
    config["ai"]["greeting_max_tokens"] = 10
    changed = sender_mod.refresh_greeting_settings(config)
    assert set(changed) == {
        "profile.ai_greeting_enabled", "profile.fixed_greeting",
        "profile.greeting_preference", "ai.greeting_max_tokens",
    }
    assert config["profile"]["ai_greeting_enabled"] is True
    assert config["profile"]["fixed_greeting"] == "新文案"
    assert config["ai"]["greeting_max_tokens"] == 99


def test_refresh_greeting_settings_missing_file_is_noop():
    config = {"_workbench_config_path": "/no/such/config.yaml", "profile": {"ai_greeting_enabled": False}}
    assert sender_mod.refresh_greeting_settings(config) == {}
    assert config["profile"]["ai_greeting_enabled"] is False


def test_greeting_change_needs_regeneration_matrix():
    on = {"profile": {"ai_greeting_enabled": True}}
    off = {"profile": {"ai_greeting_enabled": False}}
    assert sender_mod._greeting_change_needs_regeneration(on, {}) is False
    assert sender_mod._greeting_change_needs_regeneration(off, {"profile.ai_greeting_enabled": (False, True)}) is False
    assert sender_mod._greeting_change_needs_regeneration(on, {"profile.ai_greeting_enabled": (False, True)}) is True
    assert sender_mod._greeting_change_needs_regeneration(on, {"profile.greeting_preference": ("正式", "活泼")}) is True
    assert sender_mod._greeting_change_needs_regeneration(on, {"ai.greeting_max_tokens": (200, 99)}) is True
    # 固定文案改了不用重生成：发送时直接读最新文案。
    assert sender_mod._greeting_change_needs_regeneration(on, {"profile.fixed_greeting": ("旧", "新")}) is False


def test_regenerate_remaining_skips_pending_selection(tmp_path):
    db_path = tmp_path / "bosshunter.db"
    db = get_db(db_path)
    try:
        insert_job(db, {"id": "job-1", "title": "运营", "company": "A 公司"})
        insert_job(db, {"id": "job-2", "title": "客服", "company": "B 公司"})
        db.execute("UPDATE jobs SET greeting_selection='pending' WHERE id='job-2'")
        db.commit()
        seen = {}

        def fake_generate(config, job_ids=None, db_path=None):
            seen["job_ids"] = list(job_ids or [])
            seen["db_path"] = db_path
            seen["regen"] = config.get("_workbench_regenerate")
            return len(job_ids or [])

        with patch.object(sender_mod, "generate_greetings", fake_generate):
            count = sender_mod._regenerate_remaining_greetings(
                {"profile": {"ai_greeting_enabled": True}},
                db,
                [{"id": "job-1"}, {"id": "job-2"}],
                db_path=db_path,
            )
        assert count == 1
        assert seen["job_ids"] == ["job-1"]
        assert seen["db_path"] == db_path
        assert seen["regen"] is True
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 图3：浏览器显隐全局 + 任务守望
# ---------------------------------------------------------------------------

def test_show_browser_override_roundtrip():
    browser_mod.set_show_browser(False)
    assert browser_mod.get_show_browser() is False
    browser_mod.set_show_browser(True)
    assert browser_mod.get_show_browser() is True
    browser_mod.set_show_browser(False)


def test_new_tab_flips_to_foreground_when_switch_on():
    client = MagicMock()
    client.new_tab.return_value = "target-1"
    browser_mod.set_show_browser(True)
    try:
        with patch.object(browser_mod, "_ready", return_value=True), \
                patch.object(browser_mod, "_client", return_value=client):
            assert browser_mod.new_tab("https://www.zhipin.com/") == "target-1"
            client.new_tab.assert_called_once_with("https://www.zhipin.com/", background=False)
            # PDF 渲染不受开关影响：仍然后台开。
            client.new_tab.reset_mock()
            browser_mod.new_tab("file:///tmp/resume.html", background=True, honor_show_browser=False)
            client.new_tab.assert_called_once_with("file:///tmp/resume.html", background=True)
    finally:
        browser_mod.set_show_browser(False)


def test_apply_browser_visibility_follows_switch_and_hold():
    client = MagicMock()
    browser_mod.set_show_browser(False)
    browser_mod.set_verification_hold(False)
    try:
        with patch.object(browser_mod, "_client", return_value=client):
            browser_mod.apply_browser_visibility("t-1")
            client.minimize.assert_called_once_with("t-1")
            browser_mod.set_show_browser(True)
            browser_mod.apply_browser_visibility("t-1")
            client.activate.assert_called_once_with("t-1")
            # 验证码等待期间不碰窗口。
            browser_mod.set_verification_hold(True)
            client.reset_mock()
            browser_mod.apply_browser_visibility("t-1")
            client.minimize.assert_not_called()
            client.activate.assert_not_called()
    finally:
        browser_mod.set_show_browser(False)
        browser_mod.set_verification_hold(False)


def test_minimize_work_browser_skips_hold_and_panel():
    browser_mod.set_verification_hold(True)
    try:
        with patch.object(browser_mod, "runtime_targets", return_value=[{"targetId": "t-1", "url": "https://www.zhipin.com/"}]) as targets:
            browser_mod.minimize_work_browser()
            targets.assert_not_called()
    finally:
        browser_mod.set_verification_hold(False)
    client = MagicMock()
    with patch.object(browser_mod, "runtime_targets", return_value=[
        {"targetId": "panel", "url": "http://127.0.0.1:8686/"},
        {"targetId": "work", "url": "https://www.zhipin.com/"},
    ]), patch.object(browser_mod, "_client", return_value=client):
        browser_mod.minimize_work_browser()
    client.minimize.assert_called_once_with("work")


def test_task_run_sets_and_resets_show_browser():
    started = Event()
    release = Event()

    def collect_executor(task, config):
        started.set()
        release.wait(timeout=10)

    runner = WorkbenchTaskRunner({"collect": collect_executor})
    # 任务模块里 import 进来的那份 activate/minimize 由定时器和守望线程
    # 调，拦住它们、只记调用次数（沙箱里没有真浏览器）。
    try:
        with patch("bosshunter.web.tasks.activate_work_browser") as task_activate, \
                patch("bosshunter.web.tasks.minimize_work_browser") as task_minimize:
            task = runner.start("collect", {"ui": {"show_delivery_browser": True}})
            assert started.wait(timeout=5)
            # 任务跑着时开关全局是开的；0.5 秒定时器按开关值置前。
            assert browser_mod.get_show_browser() is True
            time.sleep(0.7)
            assert task_activate.called
            assert not task_minimize.called
            release.set()
            runner.wait(timeout=5)
        # v68：任务结束不再把开关复位回默认关——配置才是事实来源，
        # 开关值留在配置值上，下个任务开始时按配置重设。
        assert browser_mod.get_show_browser() is True
        assert runner.status()["last_task"]["status"] == "completed"
    finally:
        browser_mod.set_show_browser(False)
