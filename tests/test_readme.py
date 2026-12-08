"""README 是交付物的一部分：章节、可复制的命令与护栏阈值都必须留在正文里。

断言只针对「读者按文档能否跑起来」这件事：章节标题、冒烟入口、模型开关、
三条护栏阈值。措辞可改，但这些字符串一旦消失，文档就已经和代码脱节了。
"""

from pathlib import Path

ROOT = Path(__file__).parent.parent


def test_readme_covers_required_sections():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    for section in ("快速开始", "架构", "审批护栏", "Eval", "目录结构"):
        assert section in text
    # 冒烟入口与模型开关：不查源码就能跑通离线闭环、换模型
    assert "scripts/smoke.py" in text
    assert "MERCHANT_LLM_MODEL" in text
    # 护栏阈值以正文数字写死：改规则时文档会被同一处提醒（源头在 guardrails.py）
    for threshold in ("7 折", "20%", "≤ 5000 元"):
        assert threshold in text
    # RAG：知识库章节与目录行必须留在正文里
    assert "知识库" in text
    assert "knowledge/" in text
    # 长期记忆：章节必须留在正文里
    assert "长期记忆" in text
    assert "save_memory" in text
    # 会话列表：持久化、三个接口与左栏都必须留在正文里
    assert "会话列表" in text
    assert "/api/conversations" in text
