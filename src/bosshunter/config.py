"""Configuration loader for BossHunter."""

import hashlib
import hmac
import os
import secrets
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml


# 管理员密码只存哈希（PBKDF2-HMAC-SHA256），明文密码永不落盘：
# 打包方在 config.example.yaml 里写 admin.password，启动时迁移成哈希。
ADMIN_PASSWORD_MIN_LENGTH = 6
_ADMIN_PASSWORD_HASH_ITERATIONS = 200_000


def hash_admin_password(password: str) -> str:
    """Hash an admin password for storage (never store the plaintext)."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _ADMIN_PASSWORD_HASH_ITERATIONS)
    return f"pbkdf2_sha256${_ADMIN_PASSWORD_HASH_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_admin_password(password: str, stored: str | None) -> bool:
    """Check a password against a stored hash with constant-time comparison."""
    if not password or not stored:
        return False
    try:
        algorithm, iterations, salt_hex, digest_hex = stored.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations)
        )
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def get_admin_password_hash(config: dict) -> str | None:
    """Return the stored admin password hash, if one is configured."""
    admin_cfg = config.get("admin") if isinstance(config, dict) else None
    if not isinstance(admin_cfg, dict):
        return None
    value = admin_cfg.get("password_hash")
    return str(value) if value else None


# BOSS直聘城市编码映射
CITY_CODES: dict[str, str] = {
    "北京": "101010100",
    "上海": "101020100",
    "深圳": "101280600",
    "广州": "101280100",
    "杭州": "101210100",
    "成都": "101270100",
    "武汉": "101200100",
    "南京": "101190100",
    "西安": "101110100",
    "苏州": "101190400",
    "天津": "101030100",
    "重庆": "101040100",
    "郑州": "101180100",
    "长沙": "101250100",
    "东莞": "101281600",
    "佛山": "101280800",
    "合肥": "101220100",
    "厦门": "101230200",
    "青岛": "101120200",
    "大连": "101070200",
}


# 各平台登录入口（“去登录”按钮打开的地址）。
# 核实情况（2026-11-19）：BOSS 的登录页是任务给定的
# https://www.zhipin.com/web/user/login；智联 / 前程无忧 / 猎聘用公开搜索
# 与官网首页抓取都没能确认到一个专用的登录页直链（51job 首页实测只有
# “登录/注册”按钮、无链接目标），按要求不凭空编 URL，这里先用已验证的
# 官网首页作入口，点开后在首页点“登录”即可；以后核实到专用登录页再换。
PLATFORM_LOGIN_URLS: dict[str, str] = {
    "boss": "https://www.zhipin.com/web/user/login",
    "zhilian": "https://www.zhaopin.com/",
    "51job": "https://www.51job.com/",
    "liepin": "https://www.liepin.com/",
}

# 与 PLATFORM_LOGIN_URLS 一一对应：True 表示该项是官网首页入口
# （不是专用登录页直链），前端据此决定是否提示“在首页点登录”。
PLATFORM_LOGIN_URL_IS_HOMEPAGE: dict[str, bool] = {
    "boss": False,
    "zhilian": True,
    "51job": True,
    "liepin": True,
}


SUPPORTED_AI_PROVIDERS = {"anthropic", "openai_compatible", "local", "relay"}
SUPPORTED_AI_SERVICES = {"anthropic", "deepseek", "doubao", "zhipu", "custom", "local", "relay"}
AI_SERVICE_PRESETS: dict[str, dict[str, str]] = {
    "anthropic": {
        "provider": "anthropic",
        "label": "Claude / Anthropic",
        "base_url": "",
        "key_env": "ANTHROPIC_API_KEY",
    },
    "deepseek": {
        "provider": "openai_compatible",
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com",
        "key_env": "DEEPSEEK_API_KEY",
    },
    "doubao": {
        "provider": "openai_compatible",
        "label": "豆包 / 火山方舟",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "key_env": "ARK_API_KEY",
    },
    "zhipu": {
        "provider": "openai_compatible",
        "label": "智谱免费 (GLM-4.7-Flash)",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "key_env": "ZHIPU_API_KEY",
    },
    "custom": {
        "provider": "openai_compatible",
        "label": "其他 OpenAI 兼容接口",
        "base_url": "",
        "key_env": "OPENAI_API_KEY",
    },
    "local": {
        "provider": "local",
        "label": "本地规则（不用 AI）",
        "base_url": "",
        "key_env": "",
    },
    "relay": {
        # 云端中转：Key 只在服务端，exe 不带 Key，只调中转 /api/ai/chat。
        # 直连服务商的代码保留，切回直连时改配置即可。
        "provider": "relay",
        "label": "云端中转",
        "base_url": "",
        "key_env": "",
    },
}

AI_CREDENTIAL_FIELDS = ("api_key", "auth_token")

# v67：自定义固定打招呼文案的默认文案。OLD_FIXED_GREETING 是 v67 之前
# 的默认值：已保存的文案等于它（或没存）时算“没自定义过”，跟新默认
# 走；只有用户自己改过的文案才原样保留（见 _normalize_config_sections）。
OLD_FIXED_GREETING = "您好，我对贵公司的这个岗位很感兴趣，简历已附上，期待与您进一步沟通，谢谢！"
NEW_FIXED_GREETING = "您好，能和您沟通一下吗? 我对这个岗位很感兴趣!"


DEFAULTS: dict[str, Any] = {
    "profile": {
        "resume_path": "./resume.md",
        "resume_output_dir": "./data/resumes",
        "target_cities": ["北京"],
        "education": "",
        "recruitment_type": "both",
        "greeting_preference": "",
        "ai_greeting_enabled": False,
        "fixed_greeting": NEW_FIXED_GREETING,
        "job_types": ["实习", "全职", "兼职"],
        "posted_days": 7,
        "salary_min": 0,
        "salary_max": 0,
        "salary_ceil_ratio": 1.5,
        "filter_unparsed_salary": True,
        "deal_breakers": [],
        "jd_deal_breakers": [],
        "blocked_companies": [],
    },
    "search": {
        "keywords": [],
        "cities": [],  # Empty = fallback to profile.target_cities
        "city_codes": {},
        "max_pages": 3,
        "sort": "default",
        "filters": {},
        # v54 图2-6：岗位选择器多选的细分岗位方向 [{label, keywords}]。
        # 空 = 不限方向；选了方向后采集与打分都按它过滤。
        "role_picks": [],
    },
    "collection": {
        "default_order": ["boss", "zhilian", "51job", "liepin"],
        "auto_score_default": False,
        "daily_search_page_limit": 60,
        "daily_detail_page_limit": 900,
        "collection_delay_multiplier": 1.5,
        "delivery_cooldown_min_minutes": 5,
        "delivery_cooldown_max_minutes": 15,
    },
    "platforms": {
        "boss": {
            "enabled": True,
            "search": {
                "keywords": [],
                "cities": [],
                "city_codes": {},
                "max_pages": 3,
                "sort": "default",
                "filters": {},
            },
        },
        "zhilian": {
            "enabled": True,
            "search": {
                "keywords": [],
                "cities": [],
                "city_codes": {},
                "max_pages": 3,
                "sort": "default",
            },
        },
        "51job": {
            "enabled": True,
            "search": {
                "keywords": [],
                "cities": ["上海"],
                "city_codes": {"上海": "020000"},
                "max_pages": 1,
                "sort": "default",
            },
        },
        "liepin": {
            "enabled": True,
            "search": {
                "keywords": [],
                "cities": [],
                "city_codes": {},
                "max_pages": 1,
                "sort": "default",
            },
        },
    },
    "scoring": {
        "threshold": 60,
        # 符合评分标准的直接投递（v48）：打分完成后直接投递分数 >= 阈值的岗位。
        "auto_deliver_ready": False,
    },
    "ui": {
        # v68：开关 = 浏览器运行模式。关 = 后台静默无窗口（工作浏览器
        # 以 --headless=new 拉起，没有窗口、不进任务栏、不抢焦点）；
        # 开 = 可见浏览器窗口（看过程）。切换拨动后立刻重拉浏览器
        # 生效（同一配置目录，登录态不丢）；任务跑着时拨动，本轮
        # 任务结束后生效。只在点“去登录”时才强制可见，与开关无关。
        # 登录浏览器与任务浏览器共用同一份用户数据目录，隐藏时复用
        # 已登录状态。验证码页是例外（antibot 里仍会切可见，因为
        # 验证必须人眼看见）。
        "show_delivery_browser": False,
    },
    "throttle": {
        "daily_limit": 120,
        # 分平台日上限：单平台一天最多投这么多（Boss 建议 80），全局 daily_limit 仍是总天花板。
        "daily_limit_per_platform": {"boss": 80, "zhilian": 80, "51job": 80, "liepin": 80},
        # 风控保护（v22 可视化）：档位决定节奏参数表（见 antibot.RISK_TIERS），
        # 开关逐项控制底层保护是否生效；默认标准模式（v47 lucky 定）。daily_cap 是新的每日
        # 上限（默认 120），daily_limit 只留作老配置文件的兜底（见 load_config
        # 里的迁移：老文件只有 daily_limit 时抄一份给 daily_cap）。
        "risk_tier": "standard",
        "random_interval": True,
        "stage_rest": True,
        "auto_pause_on_verify": True,
        "daily_cap_enabled": True,
        "daily_cap": 120,
        "interval_min": 60,
        "interval_max": 180,
        # 两次点击之间的人性化停顿：高斯随机，默认 3-8 秒。
        "micro_delay_min": 3,
        "micro_delay_max": 8,
        "browse_before_greet": True,
        "browse_duration_min": 15,
        "browse_duration_max": 30,
        # 非 BOSS 平台详情页投递前的滚动浏览时长（秒）。
        "detail_browse_min": 6,
        "detail_browse_max": 12,
        # 多平台错峰：投递换平台时随机歇这么久（秒，高斯）。
        "platform_stagger_min": 30,
        "platform_stagger_max": 120,
        # 验证码阻断：等用户手动验证的最长等待（分钟），超时则该平台挂起。
        "captcha_wait_timeout_minutes": 120,
        # 熔断：一个平台连续失败这么多次，当天挂起。
        "breaker_max_consecutive_failures": 3,
        # 投递轮休（v48）：每投完一轮（delivery_round_size 个）就歇一次，
        # 时长在 delivery_round_rest_min/max_minutes 之间随机。
        "delivery_round_size": 20,
        "delivery_round_rest_min_minutes": 5,
        "delivery_round_rest_max_minutes": 10,
    },
    "ai": {
        "provider": "anthropic",
        "service": "anthropic",
        "model": "claude-sonnet-4-6",
        "thinking": "auto",
        "thinking_budget": 2048,
        "timeout_seconds": 180,
        "scoring_max_tokens": 8192,
        "scoring_max_attempts": 2,
        # v32：默认 3 路并发打分（上限仍为 3，用户可在配置里改回 1）。
        # 批量打分耗时主要由 AI 往返串行等待决定，并发 3 时 30 份约 3 倍提速；
        # 限流/鉴权/额度失败仍按原有逻辑暂停整批或回落本地规则，不放宽风控。
        "scoring_concurrency": 3,
        "scoring_second_review": False,
        "greeting_max_tokens": 8192,
        "greeting_review_max_tokens": 4096,
        "greeting_max_attempts": 2,
        "greeting_review_threshold": 7.0,
        "greeting_style_suggestions": False,
        "resume_tailor_enabled": False,
    },
    "auth": {
        # 鉴权展示配置（只有展示用的值，没有任何密钥）：
        # buy_url 发卡网购买链接、wechat_id 客服微信号、wechat_qr_path
        # 客服二维码图地址。改这一处，全端跟着换，不用改业务代码。
        # buy_url 故意留空：空着就不显示购买按钮，有链接再填。
        # wechat_id / 二维码图仍要 lucky 确认/替换。
        "buy_url": "",
        "wechat_id": "jmlq2004",
        "wechat_qr_path": "/wechat-qr.png",
    },
    "monitor": {
        "interval": 30,  # 分钟
        "initial_cooldown_minutes": 10,
        "chat_url": "https://www.zhipin.com/web/geek/chat",
        # v27：聊天页按平台分开配；chat_url 只留作 BOSS 的旧配置兼容，
        # 新配置走 chat_urls（其余三家默认是各平台消息中心入口，可改）。
        "chat_urls": {
            "boss": "https://www.zhipin.com/web/geek/chat",
            "zhilian": "https://i.zhaopin.com/",
            "51job": "https://i.51job.com/",
            "liepin": "https://www.liepin.com/msg/",
        },
        "max_conversations_per_cycle": 5,
        "max_consecutive_page_failures": 3,
        "max_resume_sends_per_cycle": 5,
        "auto_reply_hr_questions": False,
    },
    "follow_up": {
        "enabled": False,
        "interval_hours": 48,
        "skip_weekends": True,
    },
    "dedup": {
        "history_file": "./data/history.jsonl",
    },
    "safety": {
        "daily_platform_page_limit": 1100,
        "risk_lock_minutes": 10,
    },
    "browser": {
        "runtime": "builtin",
        "proxy_host": "127.0.0.1",
        "proxy_port": 3456,
        "chrome_ports": [9222, 9229, 9333],
        # v68：面板 --app 窗口的调试端口（与工作浏览器完全分开，cdp-proxy
        # 只扫 chrome_ports，永远连不到面板实例）。面板永远可见，不走
        # 静默模式。
        "panel_ports": [9233, 9243, 9253],
        "auto_start_proxy": True,
        "enable_port_guard": True,
        "site_patterns": True,
        # 没连上可调试浏览器时，程序自己拉一个带调试端口的浏览器实例
        # （专用配置目录，不动用户日常 Chrome）；关掉就只连现成的，
        # 不替用户开新窗口。后台巡检也不拉起。
        "auto_launch_browser": True,
        # 用户手动选的浏览器启动文件完整路径（POST /api/browser/select 写入）：
        # 只在 browser_choice="manual" 时生效；其他模式下忽略它，只按
        # 选择走自动检测（避免两个字段打架：手动路径留着，改回手动
        # 模式时不用重新填）。
        "executable_path": "",
        # 用哪个浏览器打开登录页 / 投递页 / 主界面窗口：
        # "auto" 自动选择（优先 Chrome，没有再用 Edge），
        # "chrome" / "edge" 只用本机检测到的那一个（没找到时按
        # Chrome→Edge 回落），"manual" 只用 executable_path。
        "browser_choice": "auto",
    },
}

# browser.browser_choice 的合法取值（见 DEFAULTS 注释）。
BROWSER_CHOICES = ("auto", "chrome", "edge", "manual")

# throttle.risk_tier 的合法取值（参数表见 antibot.RISK_TIERS）。
RISK_TIER_CHOICES = ("steady", "standard", "fast")


def _migrate_daily_cap(user_cfg: dict[str, Any]) -> None:
    """老配置文件只有 daily_limit 时，抄一份给新字段 daily_cap。

    只在读用户文件时做一次：DEFAULTS 里 daily_cap 已是 120，直接合
    并会把用户以前改过的 daily_limit（比如 50）盖掉。抄完下次保存
    就落盘了，之后 daily_cap 说了算，daily_limit 只留作兜底。
    """
    throttle = user_cfg.get("throttle")
    if not isinstance(throttle, dict):
        return
    if "daily_cap" in throttle or "daily_limit" not in throttle:
        return
    try:
        throttle["daily_cap"] = max(1, int(throttle["daily_limit"]))
    except (TypeError, ValueError):
        pass


def credentials_path_for(config_path: Path | None = None) -> Path:
    """Return the local credentials file paired with a config file."""
    config_path = Path(config_path or "config.yaml")
    stem = config_path.stem.lstrip(".") or "config"
    return config_path.with_name(f".{stem}.credentials.yaml")


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    """Load public settings plus local credentials, falling back to defaults."""
    cfg = _deep_copy_dict(DEFAULTS)
    config_path = Path(config_path or "config.yaml")

    # Load the private file first so a not-yet-migrated config.yaml remains the
    # source of truth until startup moves its legacy credential fields.
    credentials = _load_yaml_mapping(credentials_path_for(config_path))
    if credentials:
        _deep_merge(cfg, credentials)

    user_cfg = _load_yaml_mapping(config_path)
    if user_cfg:
        _migrate_daily_cap(user_cfg)
        _deep_merge(cfg, user_cfg)
    _normalize_config_sections(cfg)
    _validate_ai_provider(cfg)
    validate_config_send_windows(cfg)
    return cfg


def save_config(config: dict[str, Any], config_path: Path | None = None) -> None:
    """Persist settings without writing AI credentials to config.yaml."""
    validate_config_send_windows(config)
    config_path = Path(config_path or "config.yaml")
    public_config = _deep_copy_dict(config)
    # 落盘前同样归一化 browser_choice：写错了回自动选择，别让脏值进文件。
    browser_cfg = public_config.get("browser")
    if isinstance(browser_cfg, dict) and browser_cfg.get("browser_choice") not in BROWSER_CHOICES:
        browser_cfg["browser_choice"] = "auto"
    # 落盘前同样归一化 risk_tier：写错了回标准模式（v47 默认档位）。
    throttle_cfg = public_config.get("throttle")
    if isinstance(throttle_cfg, dict) and throttle_cfg.get("risk_tier", "standard") not in RISK_TIER_CHOICES:
        throttle_cfg["risk_tier"] = "standard"
    ai_cfg = public_config.get("ai")
    credentials: dict[str, Any] = {}
    if isinstance(ai_cfg, dict):
        for field in AI_CREDENTIAL_FIELDS:
            value = ai_cfg.pop(field, None)
            if value is not None and str(value).strip():
                credentials[field] = value
        # 分服务商凭证（ai.services.<服务>.api_key / auth_token）同样只进私密文件。
        services = ai_cfg.get("services")
        if isinstance(services, dict):
            service_creds: dict[str, Any] = {}
            for svc, entry in list(services.items()):
                if not isinstance(entry, dict):
                    continue
                kept: dict[str, Any] = {}
                for field in AI_CREDENTIAL_FIELDS:
                    value = entry.pop(field, None)
                    if value is not None and str(value).strip():
                        kept[field] = value
                if kept:
                    service_creds[svc] = kept
                if not entry:
                    services.pop(svc)
            if service_creds:
                credentials["services"] = service_creds
            if not services:
                ai_cfg.pop("services", None)

    # 管理员密码哈希只进私密文件；明文密码当场哈希，不落盘。
    admin_creds: dict[str, Any] = {}
    admin_cfg = public_config.get("admin")
    if isinstance(admin_cfg, dict):
        password_hash = admin_cfg.pop("password_hash", None)
        if password_hash is not None and str(password_hash).strip():
            admin_creds["password_hash"] = password_hash
        plain_password = admin_cfg.pop("password", None)
        if plain_password is not None and str(plain_password).strip():
            admin_creds["password_hash"] = hash_admin_password(str(plain_password))
        if not admin_cfg:
            public_config.pop("admin", None)

    private_path = credentials_path_for(config_path)
    private_data: dict[str, Any] = {}
    if credentials:
        private_data["ai"] = credentials
    if admin_creds:
        private_data["admin"] = admin_creds
    else:
        # 管理员密码哈希不在本次保存里：保留私密文件里已有的，
        # 用户端保存配置时不能把它清掉。
        existing_private = _load_yaml_mapping(private_path)
        existing_admin = existing_private.get("admin")
        if isinstance(existing_admin, dict) and existing_admin.get("password_hash"):
            private_data["admin"] = {"password_hash": existing_admin["password_hash"]}
    if private_data:
        _write_yaml_atomic(private_path, private_data)

    _write_yaml_atomic(config_path, public_config)

    if not private_data:
        try:
            private_path.unlink()
        except FileNotFoundError:
            pass


# H-6：设置页数字区间（与前端 lib/configValidation.ts 同一套口径，
# 改一处要同步另一处）。只校验配置里已有的字段：缺失按默认处理、不报错；
# None（前端 NaN 经 JSON 变成 null）按非法值拦住。
_CONFIG_NUMBER_RULES: tuple[tuple[str, str, float, float, bool], ...] = (
    ("search.max_pages", "最多翻几页", 1, 10, True),
    ("platforms.*.search.max_pages", "最多翻几页", 1, 10, True),
    ("scoring.threshold", "多少分以上才投", 0, 100, True),
    ("collection.daily_search_page_limit", "每天最多翻多少页", 1, 200, True),
    ("collection.daily_detail_page_limit", "每天最多打开多少个岗位", 1, 1000, True),
    ("collection.collection_delay_multiplier", "动作快慢", 1, 5, False),
    ("collection.delivery_cooldown_min_minutes", "找完先歇几分钟再投（最少）", 0, 240, True),
    ("collection.delivery_cooldown_max_minutes", "找完先歇几分钟再投（最多）", 0, 240, True),
    ("safety.daily_platform_page_limit", "每天最多打开多少个页面", 1, 2000, True),
    ("throttle.daily_cap", "每日投递上限", 1, 500, True),
    ("throttle.delivery_round_size", "一轮投递几个岗位", 1, 100, True),
    ("throttle.delivery_round_rest_min_minutes", "投完一轮之后休息几分钟（最少）", 1, 60, True),
    ("throttle.delivery_round_rest_max_minutes", "投完一轮之后休息几分钟（最多）", 1, 60, True),
    ("monitor.interval", "隔几分钟看一次", 1, 120, True),
    ("monitor.initial_cooldown_minutes", "投完先歇几分钟再看回复", 0, 120, True),
    ("monitor.max_conversations_per_cycle", "一次最多处理几段对话", 1, 20, True),
    ("monitor.max_consecutive_page_failures", "页面连续打不开几次就停", 1, 10, True),
    ("monitor.max_resume_sends_per_cycle", "一次最多发几份简历", 1, 100, True),
    ("follow_up.interval_hours", "过几小时没回就问一次", 12, 168, True),
    ("profile.salary_min", "我想要的工资（最少）", 0, 200, True),
    ("profile.salary_max", "我想要的工资（最多）", 0, 200, True),
    ("profile.salary_ceil_ratio", "工资高一点也能接受", 1, 5, False),
    ("profile.posted_days", "只要最近发布的", 0, 30, True),
)
# 薪资 max=0 表示不限：与 api_config_post 既有口径一致，max>0 时才比大小。
_CONFIG_NUMBER_RANGE_PAIRS: tuple[tuple[str, str, str, bool], ...] = (
    ("profile.salary_min", "profile.salary_max", "我想要的工资", True),
    ("collection.delivery_cooldown_min_minutes", "collection.delivery_cooldown_max_minutes", "找完先歇几分钟再投", False),
    ("throttle.delivery_round_rest_min_minutes", "throttle.delivery_round_rest_max_minutes", "投完一轮之后休息几分钟", False),
)


def validate_config_numbers(config: dict[str, Any]) -> None:
    """Reject out-of-range / non-numeric settings before persisting (H-6).

    只在保存配置时调用，不拦启动加载：旧配置里万一已有坏值，面板还能
    打开、用户改回合法值再保存；启动时拦会把面板本身挡在门外。
    """
    if not isinstance(config, dict):
        raise ValueError("配置必须是对象")
    for path, label, minimum, maximum, integer in _CONFIG_NUMBER_RULES:
        if "*" in path:
            platforms = config.get("platforms")
            if not isinstance(platforms, dict):
                continue
            paths = [path.replace("*", platform) for platform in platforms]
        else:
            paths = [path]
        for concrete_path in paths:
            # 缺失字段按默认处理、不报错；显式 null（前端 NaN 经 JSON
            # 变成 null）是已存坏值，要拦住。
            current: Any = config
            missing = False
            for key in concrete_path.split("."):
                if not isinstance(current, dict) or key not in current:
                    missing = True
                    break
                current = current[key]
            if missing:
                continue
            value = current
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{label}请填写数字")
            if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
                raise ValueError(f"{label}请填写数字")
            if integer and isinstance(value, float) and not value.is_integer():
                raise ValueError(f"{label}请填写整数")
            if value < minimum or value > maximum:
                raise ValueError(f"{label}应在 {minimum:g}–{maximum:g} 之间")
    def _value_at(path: str) -> Any:
        current: Any = config
        for key in path.split("."):
            if not isinstance(current, dict):
                return None
            current = current.get(key)
        return current

    for min_path, max_path, label, only_when_max_positive in _CONFIG_NUMBER_RANGE_PAIRS:
        min_value = _value_at(min_path)
        max_value = _value_at(max_path)
        if (
            isinstance(min_value, (int, float))
            and not isinstance(min_value, bool)
            and isinstance(max_value, (int, float))
            and not isinstance(max_value, bool)
            and (not only_when_max_positive or max_value > 0)
            and min_value > max_value
        ):
            raise ValueError(f"{label}：最少不能比最多大")


def validate_config_send_windows(config: dict[str, Any]) -> None:
    """Reject invalid windows before persisting settings or starting a task.

    投递时间窗已取消：配置里不再有 send_windows；只有旧配置里还留着
    该字段时才校验它，新配置直接通过。
    """
    from bosshunter.throttle import validate_send_windows

    throttle = config.get("throttle", {})
    if not isinstance(throttle, dict):
        raise ValueError("throttle 必须是配置对象")  # noqa: TRY004 - configuration validation reports ValueError
    windows = throttle.get("send_windows")
    if windows is None:
        return
    validate_send_windows(windows)


def migrate_legacy_credentials(config_path: Path | None = None) -> bool:
    """Move credentials out of an existing config.yaml on the next startup.

    包括 AI 凭证（legacy 字段与分服务商字段）和管理员密码：
    ``admin.password`` 明文当场哈希进私密文件，原文从 config.yaml 删除。
    """
    config_path = Path(config_path or "config.yaml")
    public_config = _load_yaml_mapping(config_path)
    moved = False

    ai_cfg = public_config.get("ai")
    if isinstance(ai_cfg, dict):
        legacy_values = {field: ai_cfg.pop(field) for field in AI_CREDENTIAL_FIELDS if field in ai_cfg}
        # 分服务商凭证（ai.services.<服务>.api_key / auth_token）同样挪进私密文件。
        services = ai_cfg.get("services")
        service_values: dict[str, dict[str, Any]] = {}
        if isinstance(services, dict):
            for svc, entry in list(services.items()):
                if not isinstance(entry, dict):
                    continue
                kept = {field: entry.pop(field) for field in AI_CREDENTIAL_FIELDS if field in entry}
                if kept:
                    service_values[svc] = kept
                if not entry:
                    services.pop(svc)
            if not services:
                ai_cfg.pop("services", None)
        if legacy_values or service_values:
            moved = True
            private_path = credentials_path_for(config_path)
            private_config = _load_yaml_mapping(private_path)
            private_ai = private_config.setdefault("ai", {})
            if not isinstance(private_ai, dict):
                private_ai = {}
                private_config["ai"] = private_ai
            for field, value in legacy_values.items():
                if value is not None and str(value).strip():
                    private_ai[field] = value
                else:
                    private_ai.pop(field, None)
            if service_values:
                private_services = private_ai.setdefault("services", {})
                if not isinstance(private_services, dict):
                    private_services = {}
                    private_ai["services"] = private_services
                for svc, kept in service_values.items():
                    merged = dict(private_services.get(svc, {})) if isinstance(private_services.get(svc), dict) else {}
                    for field, value in kept.items():
                        if value is not None and str(value).strip():
                            merged[field] = value
                        else:
                            merged.pop(field, None)
                    if merged:
                        private_services[svc] = merged
            _write_yaml_atomic(private_path, private_config)

    # 管理员密码：明文只应出现在打包方写的配置文件里，启动时哈希进私密文件。
    admin_cfg = public_config.get("admin")
    if isinstance(admin_cfg, dict):
        plain_password = admin_cfg.pop("password", None)
        if plain_password is not None and str(plain_password).strip():
            moved = True
            private_path = credentials_path_for(config_path)
            private_config = _load_yaml_mapping(private_path)
            private_admin = private_config.setdefault("admin", {})
            if not isinstance(private_admin, dict):
                private_admin = {}
                private_config["admin"] = private_admin
            private_admin["password_hash"] = hash_admin_password(str(plain_password))
            _write_yaml_atomic(private_path, private_config)
        if not admin_cfg:
            public_config.pop("admin", None)

    if not moved:
        return False

    _write_yaml_atomic(config_path, public_config)
    return True


# v49：2026-11-24 仓库改公开后泄露的中转钥匙。config.example.yaml 里
# 曾经直接写着服务端正在用的 relay_token（app_token），已泄露，启动时
# 自动迁移——存的值恰好是这个旧值时，用随包示例里的新值覆盖；别的自定
# 义值一律不动；随包示例里的值是空或占位时不换。
OLD_LEAKED_RELAY_TOKEN = "d2118d4f9923e2eee55928cce5a44c4f"


def _bundled_example_path(config_path: Path) -> Path | None:
    """Locate the bundled config.example.yaml next to this install."""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        # 打包后的 exe：示例在 _MEIPASS（即 _internal/）里，不在 exe 旁边
        # （找法与 launcher._ensure_config 一致）。
        candidates.append(Path(meipass) / "config.example.yaml")
    candidates.append(Path(config_path).parent / "config.example.yaml")
    candidates.append(Path(__file__).resolve().parents[2] / "config.example.yaml")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _looks_like_placeholder(value: str) -> bool:
    lowered = value.lower()
    return any(
        marker in lowered
        for marker in ("占位", "placeholder", "your_token", "your-token", "changeme", "待填")
    )


def migrate_leaked_relay_token(config_path: Path | None = None) -> bool:
    """Replace a leaked relay_token in config.yaml with the bundled new one.

    只在存的值恰好等于已泄露的旧值时才换；别的自定义值不动；随包示例
    里没有新值（空、占位、还是旧值）时不换。任何一步出错都返回 False，
    绝不挡启动——旧值在服务端双钥匙过渡期内仍可用，下次启动再试。
    """
    try:
        config_path = Path(config_path or "config.yaml")
        public_config = _load_yaml_mapping(config_path)
        ai_cfg = public_config.get("ai")
        if not isinstance(ai_cfg, dict):
            return False
        stored = str(ai_cfg.get("relay_token") or "").strip()
        if stored != OLD_LEAKED_RELAY_TOKEN:
            return False
        example_path = _bundled_example_path(config_path)
        if example_path is None:
            return False
        example_config = _load_yaml_mapping(example_path)
        example_ai = example_config.get("ai")
        new_token = ""
        if isinstance(example_ai, dict):
            new_token = str(example_ai.get("relay_token") or "").strip()
        if not new_token or new_token == OLD_LEAKED_RELAY_TOKEN or _looks_like_placeholder(new_token):
            return False
        ai_cfg["relay_token"] = new_token
        _write_yaml_atomic(config_path, public_config)
        return True
    except Exception:
        return False


def _load_yaml_mapping(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        content = yaml.safe_load(f) or {}
    return content if isinstance(content, dict) else {}


def _write_yaml_atomic(path: Path, data: dict[str, Any]) -> None:
    """Atomically write a local YAML file with owner-only permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            yaml.safe_dump(data, temporary, allow_unicode=True, default_flow_style=False, sort_keys=False)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.chmod(temporary_path, 0o600)
        os.replace(temporary_path, path)
        temporary_path = None
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass


def _normalize_config_sections(config: dict[str, Any]) -> dict[str, Any]:
    """Replace malformed sections and discard retired collection-count settings."""
    for section, defaults in DEFAULTS.items():
        if isinstance(defaults, dict) and not isinstance(config.get(section), dict):
            config[section] = _deep_copy_dict(defaults)

    # browser_choice 只认 auto / chrome / edge / manual，写错了回自动选择。
    browser_cfg = config.get("browser")
    if isinstance(browser_cfg, dict):
        choice = browser_cfg.get("browser_choice", "auto")
        if choice not in BROWSER_CHOICES:
            browser_cfg["browser_choice"] = "auto"

    # risk_tier 只认 steady / standard / fast，写错了回标准模式（v47 默认档位）。
    throttle_cfg = config.get("throttle")
    if isinstance(throttle_cfg, dict):
        if throttle_cfg.get("risk_tier", "standard") not in RISK_TIER_CHOICES:
            throttle_cfg["risk_tier"] = "standard"

    # v67：固定打招呼默认文案换新。存量等于旧默认（或根本没存）的算
    # “没自定义过”，跟新默认走；用户自己改过的文案原样保留不动。
    profile_cfg = config.get("profile")
    if isinstance(profile_cfg, dict):
        fixed = str(profile_cfg.get("fixed_greeting") or "").strip()
        if not fixed or fixed == OLD_FIXED_GREETING:
            profile_cfg["fixed_greeting"] = NEW_FIXED_GREETING

    return remove_retired_collection_settings(config)


def remove_retired_collection_settings(config: dict[str, Any]) -> dict[str, Any]:
    """Remove retired settings that are no longer supported."""

    # These settings existed briefly, but a result-count limit is not a page-access
    # safety control. Ignore stale values so old config files cannot re-enable it or
    # make the removed fields reappear in the Web UI/API.
    collection = config.get("collection", {})
    collection.pop("daily_new_jobs_limit", None)
    collection.pop("default_target_count", None)
    if "delivery_cooldown_min_minutes" in collection or "delivery_cooldown_max_minutes" in collection:
        collection.pop("delivery_cooldown_minutes", None)
    # v43 删掉的设置：实习开关（profile.allow_internship）与城市低产切换
    # （city_yield_policy）。老 config.yaml 里残留的值在这里清掉，不让它
    # 再出现在 Web UI/API，也不让它悄悄影响过滤。
    profile = config.get("profile", {})
    if isinstance(profile, dict):
        profile.pop("allow_internship", None)
    search = config.get("search", {})
    search.pop("target_count", None)
    if isinstance(search, dict):
        search.pop("city_yield_policy", None)
        # v67 删掉的“工资范围”下拉（search.filters.salary）：只留
        # profile.salary_min/max（千元）做薪资筛选。老 config.yaml 里
        # 残留的下拉值在这里清掉，不让它再参与筛选、也不让它在升级
        # 后幽灵生效；normalize_boss_search_filters 同样会丢掉它。
        filters = search.get("filters")
        if isinstance(filters, dict):
            filters.pop("salary", None)
    platforms = config.get("platforms", {})
    for platform_config in platforms.values():
        if isinstance(platform_config, dict):
            platform_search = platform_config.get("search", {})
            if isinstance(platform_search, dict):
                platform_search.pop("target_count", None)
                platform_search.pop("city_yield_policy", None)
                platform_filters = platform_search.get("filters")
                if isinstance(platform_filters, dict):
                    platform_filters.pop("salary", None)
    return config


def _validate_ai_provider(config: dict[str, Any]) -> None:
    """Fail fast when the configured AI provider is not supported."""
    ai_cfg = config.get("ai", {})
    provider = ai_cfg.get("provider", "anthropic")
    if provider not in SUPPORTED_AI_PROVIDERS:
        raise ValueError("当前版本支持 Claude、DeepSeek、豆包、智谱免费、自定义 OpenAI 兼容接口、云端中转或本地规则。")
    service = ai_cfg.get("service", "anthropic")
    if provider == "openai_compatible" and service == "anthropic":
        # Legacy configs only had `provider`; preserve them as custom OpenAI-compatible.
        ai_cfg["service"] = "custom"
        service = "custom"
    if service not in SUPPORTED_AI_SERVICES:
        raise ValueError("当前版本支持 Claude、DeepSeek、豆包、智谱免费、自定义 OpenAI 兼容接口、云端中转或本地规则。")
    expected_provider = AI_SERVICE_PRESETS[service]["provider"]
    if provider != expected_provider:
        ai_cfg["provider"] = expected_provider


def _deep_copy_dict(d: dict) -> dict:
    result = {}
    for k, v in d.items():
        if isinstance(v, dict):
            result[k] = _deep_copy_dict(v)
        elif isinstance(v, list):
            result[k] = v[:]
        else:
            result[k] = v
    return result


def _deep_merge(base: dict, override: dict) -> None:
    """Recursively merge override into base."""
    for k, v in override.items():
        if k in base and isinstance(base[k], dict) and isinstance(v, dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v
