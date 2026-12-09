"""User-facing error text for the workbench panel (v68).

面板只显示中文业务日志：原始异常串（英文技术串、CDP/websocket、
Traceback、文件路径、堆栈）绝不能进 GET /api/workbench 的快照。
这里只做“技术串 → 中文一句话”的映射，与前端 DashboardPage 的
taskErrorFeedback 同一份口径（后端先翻，前端只做展示）。

原始错误照样进服务端日志文件（调用方用 logging 记），只是不进
面板。已经是中文的业务句原样放行；认不得的英文技术串给一句通用
中文，不把原文贴上去。
"""

from __future__ import annotations

import re

_HAS_CJK = re.compile(r"[\u4e00-\u9fff]")
# 原始堆栈/异常的标记：出现这些就一定是没加工过的技术串。
_HAS_RAW_MARKERS = re.compile(
    r"traceback|File \"[^\"]*\", line \d+|\.py['\"]?:\d+|"
    r"^\s*at\s+\S+|Exception:|Error:",
    re.IGNORECASE | re.MULTILINE,
)

# 先匹配到的规则赢。顺序：具体原因优先，通用兜底最后。
_RULES: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"api key|authentication|unauthorized|\b401\b|\b403\b", re.IGNORECASE),
        "打分服务没连上，请稍后再试；一直不行请联系管理员。",
    ),
    (
        re.compile(
            r"chrome|cdp|websocket|browser runtime|not connected|browser.*closed|"
            r"target.*closed|session.*closed|connection refused|connection reset|"
            r"connection aborted|broken pipe",
            re.IGNORECASE,
        ),
        "浏览器连接中断了，请确认工作浏览器还在，再点“检查能不能跑”。",
    ),
    (
        re.compile(r"timeout|timed out|超时", re.IGNORECASE),
        "操作超时了，可能是网络不稳定，请重试一次。",
    ),
    (
        re.compile(r"zhipin|登录|login|needs_login|not logged", re.IGNORECASE),
        "招聘平台页面或登录状态异常，请确认账号仍处于登录状态。",
    ),
    (
        re.compile(r"captcha|verification|验证", re.IGNORECASE),
        "触发平台安全验证，请在浏览器里完成验证后继续。",
    ),
    (
        re.compile(r"rate.?limit|429|too many requests|频率", re.IGNORECASE),
        "操作太频繁被平台限制了，请稍后再试。",
    ),
]


def _map_technical_text(text: str) -> str:
    """Map a technical (non-Chinese-business) string to one Chinese sentence."""
    lowered = text.lower()
    for pattern, message in _RULES:
        if pattern.search(lowered):
            return message
    return "任务失败了，请重试一次。"


def _chinese_segments(text: str) -> list[str]:
    """Split on colons and keep the segments that read as Chinese."""
    parts = [part.strip() for part in re.split(r"[：:]", text)]
    return [part for part in parts if _HAS_CJK.search(part)]


def format_user_error(error: object | None) -> str:
    """Turn a raw exception/message into one Chinese sentence for the panel.

    空值 → 空串；已有中文的业务句 → 原样返回（只去掉首尾空白）；
    技术串 → 按规则映射；认不得的 → 通用中文，不贴原文。
    """
    if error is None:
        return ""
    text = str(error).strip()
    if not text:
        return ""
    if _HAS_RAW_MARKERS.search(text):
        return _map_technical_text(text)
    if _HAS_CJK.search(text):
        kept = _chinese_segments(text)
        joined = "：".join(kept)
        # 中文部分够长就是一句完整业务话，直接留；太短（如只剩“失败”）
        # 说明信息都在技术串里，按规则翻技术串更清楚。
        if len(joined) >= 6:
            return joined
        return _map_technical_text(text)
    return _map_technical_text(text)


def sanitize_user_log_line(line: str) -> str:
    """Filter one workbench log line for the panel (v68 backstop).

    中文业务句原样保留；纯技术串（无中文）翻成中文一句；中英混杂的
    只留中文部分。快照层兜底：写日志的地方也应直接写中文句。
    """
    if not line:
        return line
    if _HAS_RAW_MARKERS.search(line) or not _HAS_CJK.search(line):
        return format_user_error(line)
    kept = _chinese_segments(line)
    if kept and "：".join(kept) != line:
        joined = "：".join(kept)
        if len(joined) >= 6:
            return joined
    return line
