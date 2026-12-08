"""系统提示词与技能文件的结构化测试。

断言的是「装了什么」而不是「怎么写」：三个技能全部注入、必备小节存在、
只引用真实工具名、四条护栏数字与 guardrails.py 常量一致、
system prompt 写明写操作只能暂存待审批。
"""

import re
from pathlib import Path

import pytest

from core.merchant_agent.guardrails import (MAX_DAILY_PRICE_CHANGES,
                                           MAX_INCREASE_RATIO,
                                           MAX_PROMO_BUDGET,
                                           MIN_DISCOUNT_RATIO)
from core.merchant_agent.prompt import SKILL_FILES, build_system_prompt
from core.merchant_agent.tools import TOOLS

SKILLS = Path(__file__).parent.parent / "skills"

# 每个技能必备的小节（brief 指定的标题）。
REQUIRED_SECTIONS = {
    "analytics.md": ("# 技能：经营分析", "## 目标", "## 步骤", "## 禁止"),
    "inventory_alert.md": ("# 技能：库存告警", "## 计算", "## 分级", "## 输出要求"),
    "pricing_promo.md": ("# 技能：定价与促销", "## 原则", "## 流程", "## 禁止"),
}

# 技能里允许用反引号包裹的非工具标识：工具参数名、结果字段、错误码，
# 以及后端内部方法（只允许出现在「只能暂存 / 不存在」的语境里）。
FIELD_TOKENS = {
    "query", "top_k", "limit", "skus", "sku", "window_days", "new_price",
    "rationale", "evidence", "budget", "duration_days", "title", "category",
    "list_price", "current_price", "on_hand", "reserved", "inbound",
    "lead_time_days", "units_sold", "revenue", "return_rate", "points", "date",
    "units", "change_id", "status", "summary", "items", "missing",
    "error", "field", "message", "invalid_argument", "not_found", "tool_failed",
}
INTERNAL_TOKENS = {"stage_change", "apply_change"}
ALLOWED_TOKENS = set(TOOLS) | FIELD_TOKENS | INTERNAL_TOKENS


def _read(name: str) -> str:
    return (SKILLS / name).read_text(encoding="utf-8")


def _code_tokens(text: str) -> set[str]:
    """抽取反引号里的纯标识符（`skus: list[str]` 这类签名不算）。"""
    return {t for t in re.findall(r"`([^`\n]+)`", text)
            if re.fullmatch(r"[a-z][a-z0-9_]*", t)}


def test_skill_files_declared_and_present():
    assert SKILL_FILES == ("analytics.md", "inventory_alert.md", "pricing_promo.md")
    for name in SKILL_FILES:
        assert (SKILLS / name).is_file(), f"缺少技能文件: {name}"


def test_prompt_injects_all_three_skills_verbatim():
    text = build_system_prompt(SKILLS)
    for name in SKILL_FILES:
        assert _read(name).strip() in text


def test_prompt_contains_safety_and_skills():
    text = build_system_prompt(SKILLS)
    assert "不得虚构" in text
    assert "待审批" in text
    for name in ("经营分析", "库存告警", "定价促销"):
        assert name in text


def test_prompt_warns_no_direct_write():
    text = build_system_prompt(SKILLS)
    assert "无法直接修改" in text or "必须提交提案" in text


def test_prompt_routes_writes_through_staged_changes():
    text = build_system_prompt(SKILLS)
    assert "stage_change" in text
    # 一旦提到 apply_change，同一行就必须说明它不存在
    lines = [ln for ln in text.splitlines() if "apply_change" in ln]
    assert lines, "提示词应明确 apply_change 不可用"
    assert all("不存在" in ln for ln in lines)


def test_prompt_lists_every_registered_tool():
    text = build_system_prompt(SKILLS)
    for tool in TOOLS:
        assert tool in text, f"提示词未列出工具 {tool}"


def test_prompt_tokens_reference_only_real_tools():
    tokens = _code_tokens(build_system_prompt(SKILLS))
    assert set(TOOLS) <= tokens  # 抽取逻辑自检：工具名确实被抓到
    unknown = tokens - ALLOWED_TOKENS
    assert not unknown, f"提示词引用了不存在的标识: {sorted(unknown)}"


def test_skills_tokenize_to_real_tools_only():
    for name in SKILL_FILES:
        tokens = _code_tokens(_read(name))
        # 非空自检：抽取逻辑失效时不能静默通过（白名单已不含技能文件名）
        assert tokens, f"{name} 没有抽出任何反引号标识"
        unknown = tokens - ALLOWED_TOKENS
        assert not unknown, f"{name} 引用了不存在的标识: {sorted(unknown)}"


def test_skills_cover_every_registered_tool():
    combined = "\n".join(_read(n) for n in SKILL_FILES)
    for tool in TOOLS:
        assert tool in combined, f"没有任何技能用到 {tool}"


@pytest.mark.parametrize("name", SKILL_FILES)
def test_each_skill_has_mandatory_sections(name):
    text = _read(name)
    for heading in REQUIRED_SECTIONS[name]:
        assert heading in text, f"{name} 缺少小节 {heading}"
    assert "数据不足" in text, f"{name} 未说明数据不足时怎么办"


def test_analytics_cites_both_sales_tools():
    text = _read("analytics.md")
    assert "sales_summary" in text
    assert "sales_trend" in text


def test_inventory_alert_states_formula_and_thresholds():
    text = _read("inventory_alert.md")
    for token in ("可售天数", "on_hand", "reserved", "inbound"):
        assert token in text
    for days in ("14", "30", "60"):
        assert days in text
    for level in ("高危", "预警", "滞销", "动销停滞"):
        assert level in text


def test_pricing_states_all_four_guardrail_numbers():
    text = _read("pricing_promo.md")
    # 7 折下探
    assert f"{MIN_DISCOUNT_RATIO * 10:g} 折" in text
    assert f"{MIN_DISCOUNT_RATIO * 10:g}" in text.replace(" ", "")
    # 单次涨幅 ≤ 20%
    assert f"{MAX_INCREASE_RATIO:.0%}" in text
    # 24h 内 ≤ 2 次
    assert re.search(rf"24\s*小时[^\n]{{0,40}}?{MAX_DAILY_PRICE_CHANGES}\s*次", text)
    # 活动预算 ≤ 5000
    assert f"{MAX_PROMO_BUDGET:.0f}" in text


def test_pricing_pins_guardrail_direction():
    """数字对还不够：比较方向也是护栏的一部分。

    期望字符串全部由 guardrails.py 常量拼出，改常量或改符号都会失败；
    技能现有措辞已满足这些方向，测试只负责把它钉住。
    """
    text = _read("pricing_promo.md")
    floor_ratio = f"{MIN_DISCOUNT_RATIO:g}"
    ceiling_ratio = f"{1 + MAX_INCREASE_RATIO:g}"
    # 下探有下限：new_price ≥ list_price × 0.7，基准是标价
    assert f"new_price ≥ list_price × {floor_ratio}" in text
    assert f"new_price ≤ list_price × {floor_ratio}" not in text
    # 上涨有上限：new_price ≤ current_price × 1.2，基准是现价
    assert f"new_price ≤ current_price × {ceiling_ratio}" in text
    # 取值区间两端也要带对基准：[list_price 下限, current_price 上限]
    assert f"[list_price × {floor_ratio}, current_price × {ceiling_ratio}]" in text
    # 频次 ≤ 2 次：措辞必须是"不超过"
    assert re.search(
        rf"24\s*小时内[^\n]{{0,20}}?不超过\s*{MAX_DAILY_PRICE_CHANGES}\s*次", text)
    # 预算 ≤ 5000：措辞必须是"不超过"
    assert f"促销预算不超过 {MAX_PROMO_BUDGET:.0f} 元" in text


def test_pricing_never_claims_applied():
    text = _read("pricing_promo.md")
    assert "apply_change" in text  # 说明它不存在
    for line in text.splitlines():
        if "apply_change" in line:
            assert "不存在" in line
    assert "不得声称" in text


@pytest.mark.parametrize("name", SKILL_FILES)
def test_skills_are_not_stubs(name):
    assert len(_read(name)) >= 300


def test_prompt_requires_policy_lookup_with_citation():
    text = build_system_prompt(SKILLS)
    assert "search_policy" in text
    assert "出处" in text
    assert "知识库没有相关规定" in text


def test_prompt_is_compact():
    # 实测 5208 字符（三个技能合计 4057），上限 6000 即约 15% 裕量；超出说明技能膨胀，
    # 该回头砍技能而不是抬高这个数字（spec §8 的 3000 token 预算按字符数做代理指标）。
    assert len(build_system_prompt(SKILLS)) < 6000


def test_default_skills_dir_is_module_relative(tmp_path, monkeypatch):
    # 换掉 CWD 仍然能找到技能：loader 不能依赖进程工作目录
    monkeypatch.chdir(tmp_path)
    assert build_system_prompt() == build_system_prompt(SKILLS)


def test_missing_skill_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        build_system_prompt(tmp_path)


def test_blank_skill_file_raises(tmp_path):
    for name in SKILL_FILES:
        (tmp_path / name).write_text("   \n", encoding="utf-8")
    with pytest.raises(ValueError):
        build_system_prompt(tmp_path)


def test_prompt_includes_memory_section_only_when_present():
    from core.merchant_agent.memory import Memory, render_memory_section

    base = build_system_prompt(SKILLS)
    # 规则 9 原文里就引用了"商家长期记忆"段名，故这里钉渲染段的标题标记。
    assert "## 商家长期记忆" not in base
    memory = Memory(id="m1", content="不接受到 8 折以下", category="constraint",
                    created_at="2026-12-08T00:00:00Z")
    text = build_system_prompt(SKILLS, memories=[memory])
    assert text == base + render_memory_section([memory])
    assert "[约束] 不接受到 8 折以下" in text


def test_prompt_has_memory_rule():
    text = build_system_prompt(SKILLS)
    assert "save_memory" in text
    assert "只有追加能力" in text
    assert "一次性任务指令" in text
