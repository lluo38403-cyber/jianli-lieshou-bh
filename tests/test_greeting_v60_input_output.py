"""v60 greeting input/output constraints regression.

Input: every generation must pass the user's work experience and the
current job description into the prompt (experience as its own section;
JD summary limit raised 500 -> 1000 so the model does not get half a JD).
Output: only a directly sendable greeting based on those two inputs --
prompt requirement 8 says so; client-side cleaning strips packaging
lines the model sometimes wraps around the greeting, without touching
real greeting sentences.
"""

from unittest.mock import patch

from bosshunter.ai import greeter


def test_extract_work_experience_takes_section_until_next_heading():
    resume = (
        "## 基本信息\n姓名：测试\n\n"
        "## 工作经历\n2023 年入职甲公司做内容运营，负责公众号日更。\n"
        "## 教育经历\n2020 年入学。\n"
    )
    section = greeter._extract_work_experience(resume)
    assert "甲公司做内容运营" in section
    assert "教育经历" not in section


def test_extract_work_experience_falls_back_when_no_section():
    assert greeter._extract_work_experience("只有一句话的简历。") == "（未单独识别，见完整简历）"
    assert greeter._extract_work_experience("") == "（未单独识别，见完整简历）"


def test_prompt_carries_work_experience_and_full_jd():
    resume = (
        "## 基本信息\n姓名：测试\n\n"
        "## 工作经历\n2023 年入职甲公司做内容运营，负责公众号日更。\n"
        "## 教育经历\n2020 年入学。\n"
    )
    # JD 约 900 字：中段关键字在旧的 500 字上限下会被裁掉（只留头尾），
    # 新的 1000 字上限下全文都在提示词里。
    jd = "岗位内容。" * 100 + "中段关键字XYZ" + "岗位内容。" * 80
    job = {
        "title": "内容运营",
        "company": "示例公司",
        "salary": "",
        "jd": jd,
        "education": "",
        "recruitment_type": "",
        "score_reason": "",
    }
    captured = {}

    def fake_call(prompt, config, limit):
        captured["prompt"] = prompt
        return "您好，我做过内容运营。"

    with patch.object(greeter, "_call_claude", side_effect=fake_call):
        result = greeter._generate_greeting_once(job, resume, {})
    assert result == "您好，我做过内容运营。"
    prompt = captured["prompt"]
    assert "## 我的工作经历" in prompt
    assert "甲公司做内容运营" in prompt
    assert "中段关键字XYZ" in prompt
    assert "[为适配模型上下文已裁剪]" not in prompt


def test_prompt_requires_only_work_experience_and_job():
    assert "仅基于【我的工作经历】与【目标岗位】" in greeter.GREETING_PROMPT
    assert "不写任何说明、分析、标题、前缀、后缀或包装性文字" in greeter.GREETING_PROMPT


def test_packaging_lines_are_stripped():
    response = (
        "以下是为您准备的招呼语：\n"
        "您好，我做过内容运营。\n"
        "希望这条招呼语能帮到您！"
    )
    assert greeter._normalize_greeting_response(response) == "您好，我做过内容运营。"


def test_real_greeting_sentences_are_not_stripped():
    # 正常结尾句（“希望能有机会进一步沟通”）不带“这条招呼语”字样，
    # 不能被当成包装剥掉；单段招呼语整体不动。
    greeting = "您好，我做过内容运营，希望能有机会与您进一步沟通。"
    assert greeter._normalize_greeting_response(greeting) == greeting
    long_greeting = "真实经历。" * 35 + "成果周期为三个月。"
    assert greeter._normalize_greeting_response(long_greeting) == long_greeting


def test_packaging_strip_does_not_break_json_wrapper():
    response = '以下是结果：{"data":{"message":{"content":"您好，期待和您进一步沟通。"}}}'
    assert greeter._normalize_greeting_response(response) == "您好，期待和您进一步沟通。"
