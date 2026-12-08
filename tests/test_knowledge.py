"""知识库检索：分块、分词、BM25 排序与加载校验（零依赖、全离线）。"""

from pathlib import Path

import pytest

from core.merchant_agent.knowledge import KnowledgeIndex, tokenize

ROOT = Path(__file__).parent.parent
KNOWLEDGE = ROOT / "knowledge"

PRICE_DOC = """# 价格保护

## 保护期

自签收之日起 15 天内可申请价格保护。

## 适用条件

降价金额不低于 50 元，同一商品每年最多申请 2 次。
"""

RETURN_DOC = """# 退换货

## 七天无理由退货

自签收之日起 7 天内，商品不影响二次销售可申请无理由退货。

## 质量问题退换

自签收之日起 15 天内，质量问题可换货。
"""


def build(tmp_path, docs: dict[str, str]) -> KnowledgeIndex:
    for name, text in docs.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    return KnowledgeIndex.build(tmp_path)


def test_tokenize_cjk_bigrams():
    assert tokenize("价格保护") == ["价格", "格保", "保护"]


def test_tokenize_single_char_cjk_kept():
    assert tokenize("元") == ["元"]


def test_tokenize_ascii_lowercased_and_split_by_punctuation():
    assert tokenize("SKU-012 降价 50 元") == ["降价", "元", "sku", "012", "50"]


def test_chunks_keep_doc_and_section_metadata(tmp_path):
    index = build(tmp_path, {"a.md": PRICE_DOC})
    hits = index.search("价格保护期", top_k=5)
    assert [(p.doc, p.section) for p in hits] == [
        ("价格保护", "保护期"), ("价格保护", "适用条件")]


def test_search_hits_expected_section_first(tmp_path):
    index = build(tmp_path, {"a.md": PRICE_DOC, "b.md": RETURN_DOC})
    first = index.search("无理由退货多久", top_k=1)[0]
    assert first.doc == "退换货" and first.section == "七天无理由退货"


def test_no_match_returns_empty(tmp_path):
    index = build(tmp_path, {"a.md": PRICE_DOC})
    assert index.search("量子计算机") == []


def test_top_k_limits_results(tmp_path):
    index = build(tmp_path, {"a.md": PRICE_DOC, "b.md": RETURN_DOC})
    # "申请" 命中 3 个 chunk（价格保护 2 节 + 七天无理由退货），top_k=2 只截断
    assert len(index.search("申请", top_k=2)) == 2


def test_scores_are_rounded_and_repeatable(tmp_path):
    index = build(tmp_path, {"a.md": PRICE_DOC, "b.md": RETURN_DOC})
    first = index.search("退货", top_k=5)
    assert first == index.search("退货", top_k=5)
    assert all(p.score == round(p.score, 4) for p in first)


def test_body_before_first_heading_is_ignored(tmp_path):
    doc = "前言不属于任何章节。\n\n# 文档\n\n## 章节\n\n正文内容。\n"
    index = build(tmp_path, {"a.md": doc})
    assert index.search("前言") == []


def test_missing_dir_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        KnowledgeIndex.build(tmp_path / "nope")


def test_empty_dir_raises(tmp_path):
    with pytest.raises(ValueError):
        KnowledgeIndex.build(tmp_path)


def test_docs_without_sections_raise(tmp_path):
    (tmp_path / "a.md").write_text("# 只有标题\n\n没有二级章节。\n", encoding="utf-8")
    with pytest.raises(ValueError):
        KnowledgeIndex.build(tmp_path)


def test_real_corpus_is_complete():
    assert len(list(KNOWLEDGE.glob("*.md"))) == 5


def test_real_corpus_covers_policy_questions():
    index = KnowledgeIndex.build(KNOWLEDGE)
    cases = [
        ("价格保护期多久", "价格保护", "保护期"),
        ("七天无理由退货", "退换货", "七天无理由退货"),
        ("大促报名条件", "大促活动", "报名条件"),
        ("违规怎么处罚", "违规处罚", None),
        ("发票多久开出来", "发票与结算", None),
    ]
    for query, doc, section in cases:
        hits = index.search(query, top_k=1)
        assert hits, query
        assert hits[0].doc == doc, (query, hits[0])
        if section is not None:
            assert hits[0].section == section, (query, hits[0])
