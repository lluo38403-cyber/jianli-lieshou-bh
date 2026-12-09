import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import yaml


ROOT = Path(__file__).resolve().parents[1]


class PublicPrivacyTests(unittest.TestCase):
    def test_tracked_files_do_not_reference_company_api_brand(self):
        import subprocess

        blocked = "one" + "api"
        result = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files"],
            capture_output=True,
            text=True,
            check=True,
        )

        offenders = []
        for rel_path in result.stdout.splitlines():
            path = ROOT / rel_path
            if not path.is_file():
                continue
            try:
                source = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if blocked in source.lower():
                offenders.append(rel_path)

        self.assertEqual(offenders, [])


class VersionMetadataTests(unittest.TestCase):
    def test_release_version_is_consistent(self):
        import json

        import bosshunter
        from bosshunter.web.server import health

        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")

        sidebar_source = (
            ROOT
            / "src"
            / "bosshunter"
            / "web"
            / "frontend"
            / "src"
            / "components"
            / "layout"
            / "Sidebar.tsx"
        ).read_text(encoding="utf-8")

        # 简历猎手自有版本号（v2 改版定为 1.0.0，自动更新版升到 1.0.1，卡密鉴权版升到 1.0.2，万能卡显示版升到 1.0.3，面板加项目 logo 版升到 1.0.4，反检测版升到 1.0.5，界面大改版升到 1.0.6，四项紧急修复版升到 1.0.7，update.bat 卡死修复版升到 1.0.8，浏览器自动拉起+去代码日志版升到 1.0.9，update.bat 等待改 PID+进程名双重匹配版升到 1.1.0，验证 v14 bat 版升到 1.1.1，update.bat 拿掉 findstr 管道改 PowerShell 直查版升到 1.1.2，验证 v16 bat 版升到 1.1.3，去 INSTALL_DIR 末尾反斜杠修 robocopy 版升到 1.1.4，验证 v18 bat 版升到 1.1.5，黑框隐藏+更新弹窗+SmartScreen 指引+独立应用窗口版升到 1.1.6，验证 v20 的 updater 改动版升到 1.1.7，桌面快捷方式版升到 1.1.8，界面文案与交互优化版升到 1.1.10，孤儿进程清理+关窗确认版升到 1.1.11，桌面快捷方式换 logo 图标版升到 1.1.12，浏览器窗口统一+验证码误判收紧+HR 聊天页按平台分版升到 1.1.13，预检误拦+平台改名+停止卡住+启动提速+PDF 导入+浏览器落点版升到 1.1.14，启动自愈+更新重开核实版升到 1.1.15，启动提速版升到 1.1.16，自动更新弹窗复查+体检第一批版升到 1.1.17，Retry 原因码修复+窗口尺寸位置记忆+打分提速+弹窗位置版升到 1.1.18，投递跟进任务列表+已投出岗位搬家+退出统一清理版升到 1.1.19，找工作列表响应式重构+智能定制打招呼开关+去掉×离开确认版升到 1.1.20，更新一键完成+按钮文案统一+启动提速版升到 1.1.21，平台未启用文案统一+重新采集超时恢复+采集限额四平台通用+登录状态同步版升到 1.1.22，更新全程无窗口+预检去BOSS化+单实例互斥锁与启动提速版升到 1.1.23，找工作页瘦身布局+筛选折叠+动效+打分只打勾选版升到 1.1.24，安装/卸载程序版升到 1.1.25，安装默认文件夹改名+卸载清理强化版升到 1.1.26，安装向导四项修复版升到 1.1.27，安装文件夹改名+卸载探针加时与日志版升到 1.1.28，求职类型筛选改语义+薪资默认不限+去掉实习开关与城市低产切换版升到 1.1.29，打分原因写明细+状态筛选修好+排序表头激活态+HR活跃按新近程度排+这页全选版升到 1.1.30，工具栏去重+选中岗位能重新打分版升到 1.1.31，打分理由三行+分数线重算+快捷按钮也重打+选中打分没效果修好+投递双招呼修好版升到 1.1.32，投递速度三档版升到 1.1.33，55 分发光+选中全部岗位+HR 回复匹配兜底+达标自动投递+删安静投递与两项采集设置+投递轮休+跟进总开关版升到 1.1.34，钥匙泄露轮换+换筛选清勾选+HR匹配空公司名与全库唯一版升到 1.1.35，学历按等级算版升到 1.1.36，新手教程补全+授权错误显示+打分弹窗 Esc+机器码只回短码版升到 1.1.37，暂停恢复按新档位走+轮批文案说清版升到 1.1.38，等待文案精简+最近动态按投递回复时间+投递成功刷新登录态+HR拒绝进跟进+停下的任务离场版升到 1.1.39，登录状态三路回写+岗位方向多选与标题门+浏览器闪现收紧+主进度条跟阶段+全流程自动投递开关+等待倒计时与跳过版升到 1.1.40，登录状态修到底+岗位方向并进【想找的岗位】、下拉悬浮版升到 1.1.41，投递浏览器默认后台+显示浏览器开关+同公司换岗自动点沟通新职位+找新岗位弹窗同步方向+找工作页暂停停下+任务卡片写明熔断原因版升到 1.1.42，同公司已投过默认跳过+显示浏览器开关找工作投递都管+找岗位标题不写正在+被拦平台不取消自动打分+新任务覆盖旧卡片+更新说明不截断版升到 1.1.43，登录诊断三平台并行+刷新只跑一轮+HR 回复采集后补查与监测先跑一轮+删显示浏览器开关强制后台版升到 1.1.44，岗位标签去重+暂停改设置继续热生效+显示浏览器开关恢复默认关版升到 1.1.45，三页任务状态同源+终态收敛+停止原因全中文+打招呼只按工作经历与岗位写版升到 1.1.46，VPN/代理不干扰+浏览器真能关+等聊天页 3 分钟上限版升到 1.1.47，已投出按投出时间筛+今日已投出+单平台上限分流+打招呼回落标记版升到 1.1.48，超时提示去 VPN 改网络/代理版升到 1.1.49，最小化窗口开显示浏览器/前台建标签能恢复出来版升到 1.1.50，新手引导连上浏览器一步改为点登录按钮进浏览器版升到 1.1.51，首登后登录态自动识别修复版升到 1.1.52，默认打招呼文案换新+删工资范围下拉+熔断误触发修复+批量投递提示分两种状态版升到 1.1.53，浏览器静默/可见模式切换+面板日志只显示中文版升到 1.1.54，浏览器模式切换缺陷修复版升到 1.1.55，不再沿用上游 BossHunter 的 2.4.0）。
        version = "1.1.55"
        frontend = ROOT / "src" / "bosshunter" / "web" / "frontend"
        package = json.loads((frontend / "package.json").read_text(encoding="utf-8"))
        lock = json.loads((frontend / "package-lock.json").read_text(encoding="utf-8"))

        self.assertIn(f'version = "{version}"', pyproject)
        self.assertEqual(bosshunter.__version__, version)
        self.assertEqual(json.loads(health())["version"], version)
        self.assertEqual(package["version"], version)
        self.assertEqual(lock["version"], version)
        self.assertEqual(lock["packages"][""]["version"], version)
        # v2 改版已把品牌与版本号从界面上拿掉：侧边栏不得再出现旧品牌与旧版本号。
        self.assertNotIn("BossHunter", sidebar_source)
        self.assertNotIn("v2.4.0", sidebar_source)
        self.assertNotIn("v1.1.0", sidebar_source)
        # 面板加项目 logo（v8 1.0.4）：侧边栏品牌区用 logo 图，favicon 换成 logo 图，旧「猎」字 svg 删掉。
        self.assertIn('src="/logo.png"', sidebar_source)
        self.assertNotIn("sidebar-logo", sidebar_source)
        index_html = (frontend / "index.html").read_text(encoding="utf-8")
        self.assertIn('href="/favicon.png"', index_html)
        self.assertTrue((frontend / "public" / "logo.png").is_file())
        self.assertTrue((frontend / "public" / "favicon.png").is_file())
        self.assertFalse((frontend / "public" / "favicon.svg").exists())
        # 注意：README.md / CHANGELOG.md 是保留的上游历史文档，不再作为本产品的发版口径，版本测试不对其断言。


class ConfigExampleTests(unittest.TestCase):
    def test_example_uses_search_cities_list(self):
        config = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))

        self.assertIn("cities", config["search"])
        self.assertIsInstance(config["search"]["cities"], list)
        self.assertNotIn("city", config["search"])

    def test_example_salary_defaults_to_unlimited_without_internship_switch(self):
        config = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))

        self.assertNotIn("allow_internship", config["profile"])
        self.assertEqual(config["profile"]["salary_min"], 0)
        self.assertEqual(config["profile"]["salary_max"], 0)

    def test_example_includes_salary_filter_controls(self):
        config = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))

        self.assertEqual(config["profile"]["salary_ceil_ratio"], 1.5)
        self.assertIs(config["profile"]["filter_unparsed_salary"], True)

    def test_example_defaults_to_disabled_follow_up(self):
        config = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))

        self.assertIs(config["follow_up"]["enabled"], False)

    def test_example_does_not_include_prefilter_threshold(self):
        config = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))

        self.assertNotIn("prefilter_threshold", config["scoring"])


class ConfigValidationTests(unittest.TestCase):
    def test_load_config_rejects_unsupported_ai_provider(self):
        from bosshunter.config import load_config

        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.yaml"
            config_path.write_text("ai:\n  provider: openai\n", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "当前版本支持"):
                load_config(config_path)

    def test_load_config_defaults_to_not_allowing_internships(self):
        from bosshunter.config import load_config

        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.yaml"
            config_path.write_text("profile:\n  salary_min: 10\n", encoding="utf-8")

            config = load_config(config_path)

        self.assertEqual(config["profile"]["salary_ceil_ratio"], 1.5)
        self.assertIs(config["profile"]["filter_unparsed_salary"], True)
        self.assertNotIn("prefilter_threshold", config["scoring"])

    def test_load_config_defaults_to_disabled_follow_up(self):
        from bosshunter.config import load_config

        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.yaml"
            config_path.write_text("profile:\n  salary_min: 10\n", encoding="utf-8")

            config = load_config(config_path)

        self.assertIs(config["follow_up"]["enabled"], False)

    def test_load_config_strips_retired_salary_range_filter(self):
        # v67：删掉的“工资范围”下拉只剩残留值时，加载即清掉（顶层与
        # 平台镜像两处），千元范围输入不受影响。
        from bosshunter.config import load_config

        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.yaml"
            config_path.write_text(
                "profile:\n  salary_min: 5\n  salary_max: 10\n"
                "search:\n  filters:\n    salary: [5-10K]\n"
                "platforms:\n  boss:\n    search:\n      filters:\n        salary: [5-10K]\n",
                encoding="utf-8",
            )

            config = load_config(config_path)

        self.assertNotIn("salary", config["search"]["filters"])
        self.assertNotIn(
            "salary", config["platforms"]["boss"]["search"]["filters"]
        )
        self.assertEqual(config["profile"]["salary_min"], 5)
        self.assertEqual(config["profile"]["salary_max"], 10)

    def test_monitor_does_not_follow_up_when_setting_is_missing(self):
        from bosshunter.executor import monitor

        with patch.object(monitor, "get_db") as get_db:
            result = monitor._check_follow_ups({"follow_up": {}}, Mock())

        self.assertEqual(result, 0)
        get_db.assert_not_called()

    def test_monitor_does_not_follow_up_when_master_switch_is_off(self):
        # v48 图8：总开关关了，已存的子项（30 小时、周末不打扰开着）也不能
        # 触发跟进——后端只认总开关。
        from bosshunter.executor import monitor

        with patch.object(monitor, "get_db") as get_db:
            result = monitor._check_follow_ups(
                {"follow_up": {"enabled": False, "interval_hours": 30, "skip_weekends": True}},
                Mock(),
            )

        self.assertEqual(result, 0)
        get_db.assert_not_called()

    def test_reply_monitor_opens_chat_in_background(self):
        from bosshunter.executor import monitor

        tracked_job = {"id": "job-1", "status": "sent"}
        db = Mock()
        with patch.object(monitor, "get_db", return_value=db), \
             patch.object(
                 monitor,
                 "get_jobs_by_status",
                 side_effect=[[tracked_job], [], [], [], []],
             ), \
             patch.object(monitor, "new_tab", return_value="chat-target") as new_tab, \
             patch.object(monitor, "wait_for_load"), \
             patch.object(monitor, "evaluate", return_value="[]"), \
             patch.object(monitor, "close_tab"), \
             patch.object(monitor.time, "sleep"):
            result = monitor.check_replies(
                {"monitor": {"chat_url": "https://www.zhipin.com/web/geek/chat"}}
            )

        self.assertEqual(result, [])
        new_tab.assert_called_once_with(
            "https://www.zhipin.com/web/geek/chat",
            background=True,
        )

    def test_monitor_job_pages_stay_in_background(self):
        from bosshunter.executor import monitor

        with patch.object(
            monitor,
            "new_tab",
            side_effect=["job-target-1", "job-target-2"],
        ) as new_tab, \
             patch.object(monitor, "wait_for_load"), \
             patch.object(monitor, "click", return_value=False), \
             patch.object(monitor, "close_tab"), \
             patch.object(monitor, "_open_conversation_from_chat_list", return_value=None), \
             patch.object(monitor.time, "sleep"):
            result = monitor._open_conversation(
                {"url": "https://www.zhipin.com/job_detail/job-1.html"},
                {"monitor": {}},
            )

        self.assertIsNone(result)
        self.assertEqual(
            new_tab.call_args_list,
            [
                call(
                    "https://www.zhipin.com/job_detail/job-1.html",
                    background=True,
                ),
                call(
                    "https://www.zhipin.com/job_detail/job-1.html",
                    background=True,
                ),
            ],
        )


class AiPromptRegressionTests(unittest.TestCase):
    def test_scorer_prompt_uses_universal_weighted_evidence(self):
        from bosshunter.ai.scorer import SCORING_PROMPT

        self.assertIn("核心职责匹配", SCORING_PROMPT)
        self.assertIn("40分", SCORING_PROMPT)
        self.assertIn("可迁移证据", SCORING_PROMPT)
        self.assertIn("不要自行输出总分", SCORING_PROMPT)
        self.assertNotIn("卫星遥感", SCORING_PROMPT)
        self.assertNotIn("小红书/抖音", SCORING_PROMPT)

    def test_tailored_resume_prompt_preserves_platform_growth_cases(self):
        from bosshunter.ai.resume import RESUME_TAILOR_PROMPT

        self.assertIn("平台案例和量化结果", RESUME_TAILOR_PROMPT)
        self.assertIn("阅读/观看", RESUME_TAILOR_PROMPT)
        self.assertIn("粉丝增长", RESUME_TAILOR_PROMPT)


class PrefilterHardGateTests(unittest.TestCase):
    def test_anonymous_company_jobs_are_filtered_before_ai_scoring(self):
        from bosshunter.ai.prefilter import quick_score

        config = {"profile": {"deal_breakers": [], "salary_min": 0}}
        anonymous_companies = [
            "某互联网公司",
            "某500强上市公司",
            "北京某大型计算机软件上市公司",
            "上海某大型电子商务公司",
            "北京某中型企业数字化与AI服务公司",
        ]

        for company in anonymous_companies:
            with self.subTest(company=company):
                score, reason = quick_score(
                    {
                        "company": company,
                        "title": "AI产品经理",
                        "jd": "",
                        "salary": "20-30K",
                    },
                    config,
                )

                self.assertEqual(score, 0)
                self.assertEqual(reason, "匿名公司岗位")

    def test_named_company_jobs_still_pass_anonymous_company_filter(self):
        from bosshunter.ai.prefilter import quick_score

        config = {"profile": {"deal_breakers": [], "salary_min": 0}}
        score, reason = quick_score(
            {
                "company": "荣耀终端技术有限公司",
                "title": "AI产品经理",
                "jd": "",
                "salary": "20-30K",
            },
            config,
        )

        self.assertEqual(score, 100)
        self.assertEqual(reason, "预筛通过")

    def test_deal_breakers_still_match_title_only(self):
        from bosshunter.ai.prefilter import quick_score

        config = {"profile": {"deal_breakers": ["外包"], "salary_min": 0}}
        job = {"title": "AI产品经理", "jd": "非外包项目，团队稳定", "salary": "20-30K"}

        score, reason = quick_score(job, config)

        self.assertEqual(score, 100)
        self.assertEqual(reason, "预筛通过")

    def test_deal_breaker_in_title_is_filtered(self):
        from bosshunter.ai.prefilter import quick_score

        config = {"profile": {"deal_breakers": ["外包"], "salary_min": 0}}
        job = {"title": "AI产品经理 外包", "jd": "", "salary": "20-30K"}

        score, reason = quick_score(job, config)

        self.assertEqual(score, 0)
        self.assertEqual(reason, "触发排除词: 外包")

    def test_jd_deal_breaker_filters_technical_requirements(self):
        from bosshunter.ai.prefilter import quick_score

        config = {
            "profile": {
                "deal_breakers": [],
                "jd_deal_breakers": ["SQL", "Linux"],
                "salary_min": 0,
            }
        }
        job = {
            "title": "业务实施顾问",
            "jd": "需要熟悉 Linux 环境并能编写 SQL 脚本",
            "salary": "10-15K",
        }

        score, reason = quick_score(job, config)

        self.assertEqual(score, 0)
        self.assertEqual(reason, "触发JD排除词: SQL")

    def test_job_type_chips_block_unselected_internship(self):
        from bosshunter.ai.prefilter import quick_score

        config = {"profile": {"deal_breakers": [], "job_types": ["全职", "兼职"], "salary_min": 0}}
        job = {"title": "AI产品实习生", "jd": "", "salary": "3-5K"}

        score, reason = quick_score(job, config)

        self.assertEqual(score, 0)
        self.assertEqual(reason, "求职类型不符合：实习不在已选类型中")

    def test_empty_job_types_blocks_every_job(self):
        from bosshunter.ai.prefilter import quick_score

        config = {"profile": {"deal_breakers": [], "job_types": [], "salary_min": 0}}
        job = {"title": "AI工程师", "jd": "", "salary": "10-20K"}

        score, reason = quick_score(job, config)

        self.assertEqual(score, 0)
        self.assertEqual(reason, "求职类型未选：没有选中的求职类型")

    def test_unknown_type_management_trainee_is_not_blocked_by_job_type_chips(self):
        from bosshunter.ai.prefilter import quick_score

        config = {"profile": {"deal_breakers": [], "job_types": ["全职"], "salary_min": 0}}
        job = {"title": "产品管培生", "jd": "", "salary": "8-12K"}

        score, reason = quick_score(job, config)

        self.assertEqual(score, 100)
        self.assertEqual(reason, "预筛通过")

    def test_job_type_chips_let_selected_internship_pass_prefilter(self):
        from bosshunter.ai.prefilter import quick_score

        config = {"profile": {"deal_breakers": [], "job_types": ["实习", "全职", "兼职"], "salary_min": 0}}
        job = {"title": "AI Product Intern", "jd": "", "salary": "3-5K"}

        score, reason = quick_score(job, config)

        self.assertEqual(score, 100)
        self.assertEqual(reason, "预筛通过")

    def test_salary_below_minimum_is_filtered(self):
        from bosshunter.ai.prefilter import quick_score

        config = {"profile": {"deal_breakers": [], "salary_min": 100}}
        job = {"title": "AI产品经理", "jd": "", "salary": "12K"}

        score, reason = quick_score(job, config)

        self.assertEqual(score, 0)
        self.assertEqual(reason, "薪资低于硬性要求: 12K < 100K")

    def test_salary_ceiling_uses_range_lower_bound(self):
        from bosshunter.ai.prefilter import quick_score

        config = {"profile": {"deal_breakers": [], "salary_min": 7, "salary_max": 10, "salary_ceil_ratio": 1.0}}

        score, reason = quick_score({"title": "AI产品经理", "jd": "", "salary": "6-11K"}, config)

        self.assertEqual(score, 100, reason)
        score, reason = quick_score({"title": "AI产品经理", "jd": "", "salary": "15-20K"}, config)
        self.assertEqual(score, 0)
        self.assertIn("薪资远超期望上限", reason)

    def test_unparsed_salary_is_filtered_by_default_and_can_be_kept(self):
        from bosshunter.ai.prefilter import quick_score

        job = {"title": "AI产品经理", "jd": "", "salary": "面议"}
        score, reason = quick_score(job, {"profile": {"deal_breakers": [], "salary_min": 7}})
        self.assertEqual(score, 0)
        self.assertIn("无法解析", reason)

        score, reason = quick_score(
            job,
            {"profile": {"deal_breakers": [], "salary_min": 7, "filter_unparsed_salary": False}},
        )
        self.assertEqual(score, 100)
        self.assertIn("交由 AI 判断", reason)

    def test_passing_job_returns_hard_gate_pass(self):
        from bosshunter.ai.prefilter import quick_score

        config = {"profile": {"deal_breakers": ["外包", "996"], "salary_min": 15}}
        job = {"title": "AI产品经理", "jd": "", "salary": "20-30K"}

        score, reason = quick_score(job, config)

        self.assertEqual(score, 100)
        self.assertEqual(reason, "预筛通过")


class ConfirmationUiTests(unittest.TestCase):
    @patch("bosshunter.ui.confirm.Prompt.ask")
    @patch("bosshunter.ui.confirm.get_jobs_pending_confirmation")
    @patch("bosshunter.ui.confirm.get_db")
    def test_confirmation_defaults_to_individual_selection(self, get_db, get_jobs_pending_confirmation, prompt_ask):
        from bosshunter.ui.confirm import show_confirmation

        db = Mock()
        get_db.return_value = db
        get_jobs_pending_confirmation.return_value = [
            {
                "id": "job-1",
                "company": "Example",
                "title": "Engineer",
                "salary": "10-20K",
                "score": 88,
                "score_reason": "good match",
                "greeting": "",
            }
        ]
        prompt_ask.return_value = "q"

        with patch("bosshunter.ui.confirm.recompute_outsourcing") as refresh:
            result = show_confirmation({})
        self.assertEqual(refresh.call_args.args[0], db)

        self.assertFalse(result)
        self.assertEqual(prompt_ask.call_args_list[0].kwargs["default"], "s")


class DashboardPageTests(unittest.TestCase):
    def setUp(self):
        self.source = (
            ROOT
            / "src"
            / "bosshunter"
            / "web"
            / "frontend"
            / "src"
            / "pages"
            / "DashboardPage.tsx"
        ).read_text(encoding="utf-8")

    def test_dashboard_renders_monitor_execution_history(self):
        self.assertIn("MonitorExecutionView", self.source)
        self.assertIn("history", self.source)
        self.assertIn("<MonitorExecutionView", self.source)
        self.assertIn("history={history}", self.source)

    def test_dashboard_exposes_manual_refresh_button(self):
        self.assertIn("RefreshCw", self.source)
        self.assertIn("onClick={refresh}", self.source)
        self.assertIn("refreshing ? '刷新中' : '刷新一下'", self.source)
        self.assertIn("最后刷新：", self.source)
        self.assertIn("refreshing && 'animate-spin'", self.source)

    # Greeting queue progress is covered by rendered component assertions in
    # DashboardPage.test.tsx; the task panel no longer uses collapsed details.

    def test_dashboard_falls_back_to_concrete_task_status(self):
        self.assertNotIn("return '等待后端返回阶段'", self.source)
        self.assertIn("`${task.label}正在开始`", self.source)
        self.assertIn("`${task.label}正在停下`", self.source)
        self.assertIn("`${task.label}已经做完了`", self.source)
        self.assertIn("`${task.label}已经停了`", self.source)
        self.assertIn("`${task.label}这次没跑成`", self.source)
        self.assertIn("currentTaskStage(visibleTask)", self.source)

    def test_dashboard_can_stop_after_start_response_arrives(self):
        active_branch = self.source.index("if (activeTask?.mode === mode)")
        # v28：modePending 不再静默 return，改给明确反馈；顺序仍是
        # 先处理同模式卡片（停下），再拦 modePending，保证启动响应
        # 回来后仍能停下。
        pending_guard = self.source.index("if (modePending) {")

        self.assertLess(active_branch, pending_guard)
        self.assertIn("正在处理上一个操作，请稍等一下。", self.source)

    def test_dashboard_refresh_prevents_overlapping_requests(self):
        hook_source = (
            ROOT
            / "src"
            / "bosshunter"
            / "web"
            / "frontend"
            / "src"
            / "hooks"
            / "useDashboard.ts"
        ).read_text(encoding="utf-8")

        self.assertIn("refreshingRef.current", hook_source)
        self.assertIn("setLastRefreshedAt", hook_source)
        # v60：乐观更新同步改写 tasks[]（以前只写 task/last_task，跟进页
        # 列表要等下一轮 poll 才变，三页不一致），断言跟着新形状走。
        self.assertIn("setWorkbench(prev => ({ ...prev, task, last_task: task, tasks: upsertTaskSnapshot(prev.tasks, task) }))", hook_source)
        self.assertIn("scope === 'monitor' ? 2000 : 5000", hook_source)
        self.assertIn("visibilitychange", hook_source)
        self.assertIn("window.addEventListener('focus'", hook_source)

    def test_dashboard_filters_today_jobs_and_clears_hidden_selection(self):
        self.assertIn("filteredTodayJobs", self.source)
        self.assertIn("setSelected(filteredTodayJobs.map(job => job.id))", self.source)
        self.assertIn("visibleJobIds.has(id)", self.source)
        self.assertIn("今天暂时没有能投的岗位，先去找找新的吧。", self.source)

    def test_workbench_stats_distinguish_today_total_and_current_pending(self):
        self.assertIn("type StatsScope = 'today' | 'total'", self.source)
        self.assertIn("看今天", self.source)
        self.assertIn("看全部", self.source)
        self.assertIn("workbench.funnel_today", self.source)
        self.assertIn("workbench.pending_confirmation.length", self.source)
        self.assertIn("今天新找到的岗位", self.source)
        self.assertIn("等着投的岗位", self.source)
        self.assertIn("今天已投出的简历", self.source)

    def test_workbench_task_status_shows_current_run_metrics(self):
        self.assertIn("这轮看了多少", self.source)
        self.assertIn("这轮新找到", self.source)
        self.assertIn("重复的", self.source)
        self.assertIn("打分通过的", self.source)
        self.assertIn("打分筛掉的", self.source)
        self.assertIn("打分失败的", self.source)

    def test_shared_job_filter_bar_exposes_confirmed_controls(self):
        filter_source = (
            ROOT
            / "src"
            / "bosshunter"
            / "web"
            / "frontend"
            / "src"
            / "components"
            / "jobs"
            / "JobFilterBar.tsx"
        ).read_text(encoding="utf-8")

        self.assertIn("搜岗位、公司，或者打分理由", filter_source)
        self.assertIn("最低分", filter_source)
        self.assertIn("最低工资（千）", filter_source)
        self.assertIn("最高工资（千）", filter_source)
        self.assertIn("什么状态都行", filter_source)
        self.assertNotIn("招聘者活跃度", filter_source)
        self.assertIn("什么时候发布的", filter_source)
        self.assertIn("{timeAriaLabel}：全部", filter_source)
        self.assertIn("什么时候投出的", filter_source)
        self.assertIn("近 3 天", filter_source)
        self.assertIn("近 7 天", filter_source)
        self.assertIn("找到 {resultCount} 个 / 一共 {totalCount} 个", filter_source)
        self.assertIn("重置筛选", filter_source)
        self.assertIn("2xl:grid-cols-4", filter_source)
        self.assertNotIn("xl:grid-cols-8", filter_source)
        self.assertIn("flex-wrap", filter_source)
        self.assertIn("min-w-0", filter_source)

    def test_jobs_pool_uses_server_search_and_controlled_pagination(self):
        search_hook_source = (
            ROOT
            / "src"
            / "bosshunter"
            / "web"
            / "frontend"
            / "src"
            / "hooks"
            / "useJobSearch.ts"
        ).read_text(encoding="utf-8")
        jobs_table_source = (
            ROOT
            / "src"
            / "bosshunter"
            / "web"
            / "frontend"
            / "src"
            / "components"
            / "dashboard"
            / "JobsTable.tsx"
        ).read_text(encoding="utf-8")

        self.assertIn("/api/jobs/search?", search_hook_source)
        self.assertIn("250", search_hook_source)
        self.assertIn("created_within", search_hook_source)
        self.assertIn("onPageChange", jobs_table_source)
        self.assertIn("pageSize", jobs_table_source)
        # v38：HR 活跃与时间合并为一列，表头是“HR活跃 / 时间”两个排序按钮，
        # 为空回退短横线，不再写“HR 活跃吗 / 不知道 HR 活跃不活跃”。
        self.assertIn("'HR活跃', 'hr_active'", jobs_table_source)
        self.assertIn("'时间', 'created_at'", jobs_table_source)
        self.assertIn("job.hr_active || '—'", jobs_table_source)
        self.assertIn("dateStr.replace(' ', 'T')", jobs_table_source)
        self.assertIn("`${dateStr.replace(' ', 'T')}Z`", jobs_table_source)

    def test_dashboard_exposes_batch_reject_for_selected_pending_jobs(self):
        # Arrange: DashboardPage source is loaded in setUp.

        # Act / Assert
        self.assertIn("rejectSelectedJobs", self.source)
        self.assertIn("/api/workbench/reject", self.source)
        self.assertIn("不要选中的", self.source)
        self.assertIn("确定放弃这", self.source)
        self.assertIn("setSelected(prev => prev.filter", self.source)

    def test_each_pending_job_card_has_a_reject_action(self):
        self.assertIn("onReject={() => rejectSelectedJobs([job.id])}", self.source)
        self.assertIn("不要这个岗位", self.source)

    def test_dashboard_sends_ready_greetings_without_second_confirmation(self):
        # Arrange: DashboardPage source is loaded in setUp.

        # Act / Assert
        self.assertIn("sendReadyGreetings", self.source)
        self.assertIn("direct_send: true", self.source)
        self.assertIn("已直接进入发送流程", self.source)
        self.assertNotIn("confirmDeliver(pendingGreetingJobs.map", self.source)
        self.assertNotIn("confirmDeliver([job.id])}>发送招呼语", self.source)
        self.assertIn("已在当前发送队列中，请等待依次发送", self.source)
        self.assertIn("追加到当前发送队列", self.source)

    def test_dashboard_pending_greetings_can_be_rejected(self):
        # Arrange: DashboardPage source is loaded in setUp.

        # Act / Assert
        self.assertIn("const pendingGreetingJobs = workbench.pending_greetings", self.source)
        self.assertNotIn(
            "workbench.pending_greetings.filter(job => !confirmedDeliveryIds.has(job.id))",
            self.source,
        )
        self.assertIn("rejectSelectedJobs(pendingGreetingJobs.map(job => job.id))", self.source)
        pending_section = self.source[self.source.index("还没发的打招呼"):]
        self.assertIn("rejectSelectedJobs([job.id])", pending_section)
        self.assertIn(">放弃</Button>", pending_section)

    def test_dashboard_send_errors_do_not_fake_an_active_full_task(self):
        # Arrange: DashboardPage source is loaded in setUp.

        # Act / Assert
        self.assertNotIn("blockedFullTask", self.source)
        self.assertNotIn("send-errors-blocked-full-flow", self.source)
        self.assertNotIn("全流程卡在打招呼环节", self.source)
        self.assertIn("都不要了", self.source)
        self.assertIn("打招呼的话已经写好了，就是没发出去。可以再试一次，或者不要了。", self.source)
        self.assertIn("sendReadyGreetings(workbench.send_errors.map(job => job.id))", self.source)
        self.assertNotIn("confirmDeliver(workbench.send_errors.map(job => job.id))", self.source)

    def test_monitor_pending_replies_can_be_dismissed(self):
        # Arrange: DashboardPage source is loaded in setUp.

        # Act / Assert
        self.assertIn("dismissPendingReply", self.source)
        self.assertIn("/dismiss", self.source)
        self.assertIn("reply_dismissed", self.source)
        self.assertIn("放弃", self.source)

    def test_monitor_cards_link_to_the_corresponding_chat_conversation(self):
        self.assertIn("openMonitorConversation", self.source)
        self.assertIn("/open-chat", self.source)
        self.assertIn("打开和 HR 的聊天", self.source)
        self.assertIn("已在 BOSS 中定位到对应聊天对话。", self.source)
        self.assertNotIn("https://www.zhipin.com/web/geek/chat?jobId=${encodeURIComponent(item.job_id)}", self.source)

    def test_monitor_cards_render_scrollable_hr_ai_conversation_history(self):
        self.assertIn("monitorConversationMessages(item, history)", self.source)
        self.assertIn("const resumeRequestParsed", self.source)
        self.assertIn("candidate.action === 'needs_resume'", self.source)
        self.assertIn("max-h-[260px]", self.source)
        self.assertIn("overflow-y-auto", self.source)
        self.assertNotIn("可上下滚动", self.source)
        self.assertNotIn("{fromHr ? 'HR' : 'AI 已回答'}", self.source)
        self.assertIn("{fromHr ? 'HR' : 'AI'}", self.source)
        self.assertIn("grid-cols-[28px_minmax(0,1fr)]", self.source)
        self.assertNotIn("{message.time || item.created_at}", self.source)
        self.assertNotIn("监测记录时间", self.source)
        self.assertIn("建议这样回（还没发）", self.source)
        self.assertIn("定制简历已经发过去了，聊天记录在上面。", self.source)

    def test_monitor_replied_tab_keeps_each_outbound_round(self):
        self.assertIn("const repliedRecords = history.filter(isOutboundReplyRecord)", self.source)
        self.assertIn("最近 7 天还没有回复过谁。", self.source)
        self.assertIn("parseHistoryDetail(item).schema.startsWith('replied.')", self.source)
        self.assertIn("item.action === 'auto_replied'", self.source)
        self.assertIn("item.action === 'resume_sent'", self.source)
        self.assertIn("item.action === 'needs_resume' && !isResumeRequestResolved(item, history)", self.source)

    def test_monitor_shows_detected_hr_messages_while_full_chat_is_loading(self):
        self.assertIn("item.action === 'hr_reply_detected'", self.source)
        self.assertIn("isDetectedReplyResolved", self.source)
        self.assertIn("detectedReplies", self.source)
        self.assertIn("detectedReplyPreview", self.source)
        self.assertIn("HR 刚回了新消息，正在看完整对话，马上给你建议。", self.source)
        self.assertIn("prepareDetectedReply", self.source)
        self.assertIn("/prepare-reply", self.source)
        self.assertIn("看看 HR 说了啥", self.source)
        self.assertNotIn("disabled={!canReply}", self.source)

    def test_monitor_resolution_parser_shows_manual_reply_and_hr_question(self):
        history_detail_source = (
            ROOT
            / "src"
            / "bosshunter"
            / "web"
            / "frontend"
            / "src"
            / "lib"
            / "historyDetail.ts"
        ).read_text(encoding="utf-8")

        self.assertIn("item.detail_payload.manual_reply", history_detail_source)
        self.assertIn("item.detail_payload.pending_hr_question", history_detail_source)
        self.assertIn("item.detail_payload.pending_history_id", history_detail_source)

    def test_monitor_surfaces_resume_generation_failures_as_pending_items(self):
        # Arrange: DashboardPage source is loaded in setUp.

        # Act / Assert
        self.assertIn("item.action === 'resume_failed'", self.source)
        self.assertIn("isResumeFailureResolved", self.source)
        self.assertIn("resumeFailures", self.source)
        self.assertIn("pendingItems", self.source)
        self.assertIn("displayedHistory", self.source)
        self.assertIn("定制简历这次没做出来，还没有能下载的文件，你手动处理一下，或者等会儿再试。", self.source)
        self.assertIn("没弄成的原因", self.source)
        self.assertIn("parsed.systemReason", self.source)
        self.assertIn("Boolean(item.resolved || item.resume_path)", self.source)
        self.assertNotIn("hrText || item.detail || getActionLabel(item.action)", self.source)

    def test_monitor_parses_legacy_resume_failure_text_as_a_system_reason(self):
        history_detail_source = (
            ROOT
            / "src"
            / "bosshunter"
            / "web"
            / "frontend"
            / "src"
            / "lib"
            / "historyDetail.ts"
        ).read_text(encoding="utf-8")

        self.assertIn("item.action === 'resume_failed' ? '' : payloadReply", history_detail_source)
        self.assertIn(
            "item.action === 'resume_failed' ? payloadReply : ''",
            history_detail_source,
        )

    def test_dashboard_shows_automatic_task_deadline_and_stop_reason(self):
        self.assertIn("截止 ", self.source)
        self.assertIn("visibleTask.deadline_at", self.source)
        self.assertIn("visibleTask.stop_reason", self.source)


class SidebarTests(unittest.TestCase):
    def setUp(self):
        # Arrange
        self.source = (
            ROOT
            / "src"
            / "bosshunter"
            / "web"
            / "frontend"
            / "src"
            / "components"
            / "layout"
            / "Sidebar.tsx"
        ).read_text(encoding="utf-8")

    def test_sidebar_star_link_places_github_icon_left_and_centers_star_label(self):
        # v2 改版已删 GitHub 外链与 Star 提示：侧边栏不得再出现 GitHub 相关内容。
        self.assertNotIn("GitHub", self.source)
        self.assertNotIn("github.com", self.source)
        self.assertNotIn("Star", self.source)
        self.assertNotIn("text-star", self.source)
        self.assertIn("简历猎手", self.source)

    def test_sidebar_fetches_unresolved_reply_count(self):
        # Act / Assert
        self.assertIn("/api/history/unresolved-replies/count", self.source)
        self.assertNotIn("item.action === 'reply_pending'", self.source)


class HeaderTests(unittest.TestCase):
    def setUp(self):
        # Arrange
        self.source = (
            ROOT
            / "src"
            / "bosshunter"
            / "web"
            / "frontend"
            / "src"
            / "components"
            / "layout"
            / "Header.tsx"
        ).read_text(encoding="utf-8")

    def test_header_version_metadata_right_side_omits_duplicate_console_label(self):
        # Act / Assert
        self.assertNotIn("v2.1 · 本地控制台", self.source)
        self.assertIn("正在本地运行", self.source)


class ConfigPageTests(unittest.TestCase):
    def setUp(self):
        # Arrange
        self.source = (
            ROOT
            / "src"
            / "bosshunter"
            / "web"
            / "frontend"
            / "src"
            / "pages"
            / "ConfigPage.tsx"
        ).read_text(encoding="utf-8")
        self.hook_source = (
            ROOT
            / "src"
            / "bosshunter"
            / "web"
            / "frontend"
            / "src"
            / "hooks"
            / "useConfig.ts"
        ).read_text(encoding="utf-8")

    def test_config_page_does_not_render_prefilter_threshold(self):
        # Act / Assert
        self.assertNotIn("prefilter_threshold", self.source)
        self.assertNotIn("预筛阈值", self.source)

    def test_config_page_has_no_allow_internship_switch(self):
        self.assertNotIn("实习、管培生的岗位也要", self.source)
        self.assertNotIn("profile.allow_internship", self.source)
        self.assertNotIn("接受实习/管培岗位", self.source)

    def test_config_page_has_no_salary_range_dropdown(self):
        # v67：删掉的“工资范围”下拉不得再出现在设置页；千元范围输入还在。
        self.assertNotIn("工资范围", self.source)
        self.assertNotIn("BOSS_FILTER_OPTIONS.salary", self.source)
        self.assertIn("我想要的工资（千元）", self.source)
        self.assertIn("profile.salary_min", self.source)
        self.assertIn("profile.salary_max", self.source)

    def test_config_page_exposes_jd_deal_breakers(self):
        self.assertIn("岗位介绍里有这些词也不要", self.source)
        self.assertIn("profile.jd_deal_breakers", self.source)
        self.assertIn("岗位介绍里有这些词，打分之前就直接跳过。", self.source)

    def test_config_page_exposes_salary_filter_controls(self):
        self.assertIn("工资高一点也能接受", self.source)
        self.assertIn("profile.salary_ceil_ratio", self.source)
        self.assertIn("过滤面议/无法解析薪资", self.source)
        self.assertIn("profile.filter_unparsed_salary", self.source)

    def test_config_page_api_failure_displays_error_instead_of_infinite_loading(self):
        # Act / Assert
        self.assertIn("error", self.hook_source)
        self.assertIn("!configRes.ok", self.hook_source)
        self.assertIn("!schemaRes.ok", self.hook_source)
        self.assertIn("设置没打开", self.source)
        self.assertIn("请确认简历猎手还在运行，然后刷新页面再试。", self.source)
        self.assertIn("error", self.source)

    def test_follow_up_switch_defaults_to_off_when_config_field_is_missing(self):
        self.assertIn("config.follow_up?.enabled ?? false", self.source)

    def test_config_page_merges_boss_safety_and_throttle_settings(self):
        self.assertEqual(self.source.count('title="每天投多少、怎么投"'), 1)
        self.assertNotIn('title="BOSS 直聘采集安全"', self.source)
        self.assertNotIn('title="反检测设置"', self.source)
        self.assertIn('label="动作快慢（越大越慢）"', self.source)
        self.assertNotIn('label="BOSS 采集间隔倍数"', self.source)

    def test_random_delivery_cooldown_is_in_delivery_settings_before_monitor(self):
        # AI 设置区已从用户前端移走（改走管理员面板），投递设置仍在监控设置之前。
        self.assertNotIn('title="AI 设置"', self.source)
        anti_monitor_index = self.source.index('title="每天投多少、怎么投"')
        monitor_index = self.source.index('title="多久看一次 HR 回复"')

        self.assertLess(anti_monitor_index, monitor_index)
        self.assertNotIn("BOSS 页面访问相关设置同时用于采集和监测", self.source)
        self.assertIn("collection.delivery_cooldown_min_minutes", self.source)
        self.assertIn("collection.delivery_cooldown_max_minutes", self.source)
        self.assertNotIn("collection.delivery_cooldown_minutes", self.source)

    def test_minimum_and_maximum_fields_share_compact_range_controls(self):
        for label in (
            "我想要的工资（千元）",
            "投完一轮之后休息几分钟再继续投递",
            "找完先歇几分钟再投",
        ):
            self.assertIn(f'label="{label}"', self.source)

        for retired_label in (
            "BOSS 风险暂停最少分钟",
            "BOSS 风险暂停最多分钟",
            # v48：“出问题先歇几分钟”连同冷却逻辑一起删了，位置让给轮休。
            "出问题先歇几分钟",
            "BOSS 采集后投递冷却最少（分钟）",
            "BOSS 采集后投递冷却最多（分钟）",
            "最短间隔 (秒)",
            "最长间隔 (秒)",
            "浏览最短时长 (秒)",
            "浏览最长时长 (秒)",
            # 风控档位接管节奏后，这两个原始数值输入退役（档位表定间隔/浏览时长）。
            "每投一个隔几秒",
            "假装看几秒",
        ):
            self.assertNotIn(f'label="{retired_label}"', self.source)

    def test_boss_page_limit_estimate_is_directly_below_max_pages(self):
        max_pages_field = self.source.index('<Field label="最多翻几页">')
        estimate = self.source.index('最多要翻 {bossTheoreticalPages} 页', max_pages_field)
        field_end = self.source.index('</Field>', max_pages_field)

        self.assertLess(estimate, field_end)


class ConfigSchemaTests(unittest.TestCase):
    def setUp(self):
        import json

        self.schema_source = (
            ROOT / "src" / "bosshunter" / "web" / "config_schema.json"
        ).read_text(encoding="utf-8")
        self.schema = json.loads(self.schema_source)

    def test_schema_does_not_include_prefilter_threshold(self):
        self.assertNotIn("prefilter_threshold", self.schema_source)

    def test_schema_has_no_allow_internship(self):
        profile = next(section for section in self.schema["sections"] if section["key"] == "profile")
        keys = [field["key"] for field in profile["fields"]]

        self.assertNotIn("allow_internship", keys)
        self.assertNotIn("接受实习/管培岗位", self.schema_source)

    def test_schema_includes_salary_filter_controls(self):
        profile = next(section for section in self.schema["sections"] if section["key"] == "profile")
        fields = {field["key"]: field for field in profile["fields"]}

        self.assertEqual(fields["salary_ceil_ratio"]["label"], "薪资上限放宽倍数")
        self.assertEqual(fields["salary_ceil_ratio"]["default"], 1.5)
        self.assertEqual(fields["filter_unparsed_salary"]["type"], "switch")
        self.assertIs(fields["filter_unparsed_salary"]["default"], True)

    def test_schema_defaults_to_disabled_follow_up(self):
        follow_up = next(section for section in self.schema["sections"] if section["key"] == "follow_up")
        enabled = next(field for field in follow_up["fields"] if field["key"] == "enabled")

        self.assertEqual(enabled["label"], "启用自动跟进")
        self.assertEqual(enabled["type"], "switch")
        self.assertIs(enabled["default"], False)


class ScorerPrefilterTests(unittest.TestCase):
    def setUp(self):
        self.source = (ROOT / "src" / "bosshunter" / "ai" / "scorer.py").read_text(encoding="utf-8")

    def test_scorer_no_longer_depends_on_prefilter_threshold(self):
        self.assertNotIn("prefilter_threshold", self.source)
        self.assertIn("if qs == 0:", self.source)

    def test_scorer_prompt_includes_salary_ceiling_context(self):
        self.assertIn("期望薪资区间", self.source)
        self.assertIn("薪资上限放宽线", self.source)
        self.assertIn("salary_ceil_ratio", self.source)


if __name__ == "__main__":
    unittest.main()
