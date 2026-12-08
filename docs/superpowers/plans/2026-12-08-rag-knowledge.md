# RAG 知识库（search_policy）实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 给 merchant-copilot 增加本地知识库检索：政策类问题先查再答、回答带出处，工具结果与引用通过 SSE 与前端 chip 呈现。

**Architecture:** `knowledge/` 5 篇政策 Markdown 按 `##` 分块，纯 Python BM25（中文二字组）建只读索引 `KnowledgeIndex`；注册第 7 个只读工具 `search_policy`；Agent 在工具结果落历史后发 `tool_result` 事件；`create_app`/`Agent`/`dispatch_tool` 三处做可选注入，既有调用全部兼容。

**Tech Stack:** Python 3.x（零新依赖）、pydantic（既有）、FastAPI/SSE（既有）、Vue 3 + Element Plus（既有）、pytest（asyncio_mode=auto）。

**Spec:** `docs/superpowers/specs/2026-12-08-rag-knowledge-design.md`

## Global Constraints

- BM25 参数：`k1=1.5`，`b=0.75`；分块按 `## `，chunk = `{doc, section, text}`；`# ` 记文档标题。
- 分词：连续 CJK 串切二字组（长度 1 保留单字）；连续 ASCII 字母/数字转小写整词；其余为分隔符。
- 工具名 `search_policy`，参数 `query`（非空白）与 `top_k`（默认 3，范围 1..5）。
- 单段正文 > 400 字时截断为前 400 字 + `…`（结果长度 401）。
- SSE 事件（只增不改）：`{"type": "tool_result", "name": "search_policy", "citations": [{"doc": ..., "section": ...}]}`，工具结果已落历史之后、下一次模型调用之前发出；仅当结果含 `passages` 时发。
- 提示词规则 8 原文：`涉及平台规则/政策（价格保护、退换货、大促报名、违规处罚、发票）的问题，必须先调用 search_policy 再回答；回答标注出处（文档·章节）。检索未命中就直说"知识库没有相关规定"，禁止编造。政策条款不改变审批护栏的硬阈值。`
- `knowledge/` 缺失 / 无 md / 全部无 `##` 章节 → 启动即报错（不静默降级）。
- 错误分类不变：`invalid_argument` / `not_found` / `tool_failed` / `unknown_tool`；知识库未注入 → `tool_failed: 知识库未初始化`。
- `dispatch_tool(name, args, backend)` 三参调用兼容；`Agent(backend, llm, prompt, max_steps=N)` 关键字调用兼容。
- 零新依赖；测试全离线、零 token。
- 前端改动后必须 `npm run build` 重新输出到 `web/`（保持「一条 uvicorn 命令」承诺），构建产物随提交。
- 走用户既有工作流：直接在 `main` 上按任务提交；每个任务结束时全量 `pytest` 必须绿。

---

### Task 1: 检索模块 `KnowledgeIndex` + 政策语料

**Files:**
- Create: `knowledge/price_protection.md`
- Create: `knowledge/returns.md`
- Create: `knowledge/campaign.md`
- Create: `knowledge/violations.md`
- Create: `knowledge/invoices.md`
- Create: `core/merchant_agent/knowledge.py`
- Test: `tests/test_knowledge.py`

**Interfaces:**
- Produces: `tokenize(text: str) -> list[str]`
- Produces: `Passage`（frozen dataclass：`doc: str, section: str, text: str, score: float`）
- Produces: `KnowledgeIndex.build(dir: Path) -> KnowledgeIndex`；`index.search(query: str, top_k: int = 3) -> list[Passage]`（后续 Task 2/3 依赖这两个签名）

- [ ] **Step 1: 写失败测试**

创建 `tests/test_knowledge.py`（先不写真实语料测试，最后一步补）：

```python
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
    assert len(index.search("天", top_k=2)) == 2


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
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/Scripts/python -m pytest tests/test_knowledge.py -q`
Expected: 收集阶段失败，`ModuleNotFoundError: No module named 'core.merchant_agent.knowledge'`

- [ ] **Step 3: 实现 `core/merchant_agent/knowledge.py`**

```python
"""本地知识检索：Markdown 按节分块 + BM25（中文二字组）。

零依赖、确定性：构建后只读，同分按文档加载顺序稳定排序。
接口只暴露 `build` / `search`，未来换向量实现不动调用方。
"""

import math
import re
from dataclasses import dataclass
from pathlib import Path

__all__ = ["KnowledgeIndex", "Passage", "tokenize"]

_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")
_WORD_RUN = re.compile(r"[A-Za-z0-9]+")

# BM25 参数是 spec 定下的固定值，改它等于改检索行为，测试与文档都要同步
_K1 = 1.5
_B = 0.75

# 单段正文进入工具结果前的截断上限（spec §5）
MAX_PASSAGE_CHARS = 400


def tokenize(text: str) -> list[str]:
    """CJK 二字组 + ASCII/数字小写整词；顺序无关（BM25 是词袋）。"""
    tokens: list[str] = []
    for run in _CJK_RUN.findall(text):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    tokens.extend(word.lower() for word in _WORD_RUN.findall(text))
    return tokens


@dataclass(frozen=True)
class Passage:
    doc: str
    section: str
    text: str
    score: float


@dataclass(frozen=True)
class _Chunk:
    doc: str
    section: str
    text: str
    tokens: tuple[str, ...]


def _chunk_markdown(source: str) -> list[tuple[str, str, str]]:
    """按 `#` / `##` 切块；`#` 之前的内容、空正文的章节都丢弃。"""
    doc = ""
    section = ""
    body: list[str] = []
    out: list[tuple[str, str, str]] = []

    def flush() -> None:
        text = "\n".join(body).strip()
        if doc and section and text:
            out.append((doc, section, text))

    for line in source.splitlines():
        if line.startswith("## "):
            flush()
            section = line[3:].strip()
            body = []
        elif line.startswith("# "):
            flush()
            doc = line[2:].strip()
            section = ""
            body = []
        else:
            body.append(line)
    flush()
    return out


class KnowledgeIndex:
    """构建后只读的 BM25 索引；查询分词与构建分词共用同一管线。"""

    def __init__(self, chunks: list[_Chunk]):
        self._chunks = chunks
        self._tf: list[dict[str, int]] = []
        self._df: dict[str, int] = {}
        lengths: list[int] = []
        for chunk in chunks:
            counts: dict[str, int] = {}
            for token in chunk.tokens:
                counts[token] = counts.get(token, 0) + 1
            self._tf.append(counts)
            lengths.append(len(chunk.tokens))
            for token in counts:
                self._df[token] = self._df.get(token, 0) + 1
        self._n = len(chunks)
        self._avgdl = sum(lengths) / len(lengths) if lengths else 0.0

    @classmethod
    def build(cls, dir: Path) -> "KnowledgeIndex":
        base = Path(dir)
        if not base.is_dir():
            raise FileNotFoundError(f"知识库目录缺失: {base}")
        files = sorted(base.glob("*.md"))
        if not files:
            raise ValueError(f"知识库目录没有 Markdown 文档: {base}")
        chunks: list[_Chunk] = []
        for path in files:
            for doc, section, text in _chunk_markdown(path.read_text(encoding="utf-8")):
                # 标题也进索引：查询常直接引用文档/章节名
                tokens = tuple(tokenize(f"{doc} {section} {text}"))
                chunks.append(_Chunk(doc, section, text, tokens))
        if not chunks:
            raise ValueError(f"知识库文档没有任何章节（##）: {base}")
        return cls(chunks)

    def search(self, query: str, top_k: int = 3) -> list[Passage]:
        terms = set(tokenize(query))
        if not terms:
            return []
        scored: list[tuple[float, int]] = []
        for i, counts in enumerate(self._tf):
            length = sum(counts.values())
            score = 0.0
            for term in terms:
                tf = counts.get(term, 0)
                if not tf:
                    continue
                df = self._df[term]
                idf = math.log(1 + (self._n - df + 0.5) / (df + 0.5))
                score += idf * tf * (_K1 + 1) / (
                    tf + _K1 * (1 - _B + _B * length / self._avgdl))
            if score > 0:
                scored.append((score, i))
        # 同分按构建顺序（文件名排序）稳定；截断由 top_k 决定
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [Passage(self._chunks[i].doc, self._chunks[i].section,
                        self._chunks[i].text, round(score, 4))
                for score, i in scored[:top_k]]
```

- [ ] **Step 4: 跑测试确认通过**

Run: `.venv/Scripts/python -m pytest tests/test_knowledge.py -q`
Expected: 全部 PASS（12 个用例）

- [ ] **Step 5: 写真实语料（5 篇）**

`knowledge/price_protection.md`：

```markdown
# 价格保护

## 保护期

自签收之日起 15 天内，商品出现降价可申请价格保护。

## 降价认定

申请时降价金额不低于 50 元，或降幅不低于 5%；同一商品每年最多申请 2 次价格保护。

## 申请流程

在订单详情页提交申请，商家应在 3 个工作日内完成审核，审核通过后退还差价。
```

`knowledge/returns.md`：

```markdown
# 退换货

## 七天无理由退货

自签收之日起 7 天内，商品不影响二次销售可申请无理由退货，往返运费由买家承担。

## 质量问题退换

自签收之日起 15 天内，商品存在质量问题可申请退货或换货，运费由商家承担。

## 大件商品

大件家电退货运费按实际物流计费，单件最高补贴 100 元。

## 退货率异常

商品月度退货率超过 10% 时，商家需提交品质复盘；连续两个月超标将触发平台抽检。
```

`knowledge/campaign.md`：

```markdown
# 大促活动

## 报名条件

近 30 天内有成交记录，且活动价满足平台价格保护要求的商品可报名大促。报名商品库存不低于 50 件，可售天数不低于 7 天。

## 价格要求

活动价不得低于商品标价的 7 折；同一商品在活动开始前 7 天内不得上调标价。

## 预算规则

单场活动预算不超过 5000 元；超过部分需拆分为多场活动，不得虚报预算。

## 审核与违规

报名提交后 2 个工作日内完成审核。活动期间擅自提价或虚报库存的，取消本次资格并扣 2 分。
```

`knowledge/violations.md`：

```markdown
# 违规处罚

## 处罚等级

违规处罚分为三级：警告、扣分、清退。每季度累计扣满 12 分的店铺将被清退。

## 常见违规

- 虚假宣传：商品描述与实际不符，扣 2 分。
- 价格欺诈：虚构原价或先涨后降，扣 4 分。
- 虚假发货：上传无效物流单号，扣 2 分。

## 申诉

处罚生效后 7 天内可提交申诉，平台在 5 个工作日内给出复核结果。
```

`knowledge/invoices.md`：

```markdown
# 发票与结算

## 开票时效

确认收货后 30 天内可申请开具发票，超过 30 天不再受理。

## 电子发票

电子普通发票在申请后 48 小时内开出，可直接下载。

## 增值税专用发票

申请专票需先完成一般纳税人资质审核，审核周期为 3 个工作日。

## 结算周期

货款在确认收货后 T+7 结算；存在未处理退货的订单顺延至退货完成后结算。
```

- [ ] **Step 6: 补真实语料测试并跑全文件**

在 `tests/test_knowledge.py` 末尾追加：

```python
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
```

Run: `.venv/Scripts/python -m pytest tests/test_knowledge.py -q`
Expected: 全部 PASS。若某个查询未命中预期文档，调整该篇正文用词（术语贴近查询原词），**不改断言放宽方向**。

- [ ] **Step 7: 全量测试并提交**

Run: `.venv/Scripts/python -m pytest -q`
Expected: 全绿（180 旧 + 14 新）。

```bash
git add knowledge core/merchant_agent/knowledge.py tests/test_knowledge.py
git commit -m "feat: 新增知识库检索模块与平台政策语料（BM25 + 中文二字组）"
```

---

### Task 2: 注册 `search_policy` 工具 + 提示词规则 8

**Files:**
- Modify: `core/merchant_agent/tools.py`（docstring:9、imports、新增 Args/handler、`TOOLS`、`dispatch_tool`）
- Modify: `core/merchant_agent/prompt.py`（`TEMPLATE` 硬性规则与工具清单）
- Modify: `skills/pricing_promo.md`（流程第 4 步补政策前置）
- Test: `tests/test_tools.py`（`EXPECTED_TOOLS`、schema 数量、新增 5 个用例）
- Test: `tests/test_prompt.py`（`FIELD_TOKENS` 加 `top_k`、新增 1 个断言）

**Interfaces:**
- Consumes: `KnowledgeIndex.build/search`、`Passage`（Task 1）
- Produces: `dispatch_tool(name, args, backend, knowledge=None)`（Task 3 的 Agent 依赖）；`TOOLS["search_policy"]`；工具结果 `{"query": str, "passages": [{"doc","section","text","score"}]}`

- [ ] **Step 1: 更新失败测试**

在 `tests/test_tools.py` 现有 import 之后追加两行 import，并把 `EXPECTED_TOOLS` 与 schema 数量断言改为：

```python
from pathlib import Path

from core.merchant_agent.knowledge import KnowledgeIndex

EXPECTED_TOOLS = {"list_products", "get_stock", "sales_summary",
                  "sales_trend", "propose_price_change", "propose_promo_campaign",
                  "search_policy"}
```

并把 `test_registry_excludes_write_effect_tools` 的 `len(TOOL_SCHEMAS) == 6` 改为 `== 7`。

追加：

```python
POLICY_DOC = """# 价格保护

## 保护期

自签收之日起 15 天内可申请价格保护。
"""


def _knowledge(tmp_path):
    (tmp_path / "a.md").write_text(POLICY_DOC, encoding="utf-8")
    return KnowledgeIndex.build(tmp_path)


def test_search_policy_without_knowledge_returns_structured_error():
    r = dispatch_tool("search_policy", {"query": "价格保护"}, SpyBackend(":memory:"))
    assert r == {"error": "tool_failed", "message": "知识库未初始化"}


def test_search_policy_returns_passages(tmp_path):
    index = _knowledge(tmp_path)
    r = dispatch_tool("search_policy", {"query": "价格保护期"},
                      SpyBackend(":memory:"), index)
    assert r["query"] == "价格保护期"
    first = r["passages"][0]
    assert first["doc"] == "价格保护" and first["section"] == "保护期"
    assert isinstance(first["score"], float) and first["score"] > 0
    json.dumps(r, ensure_ascii=False)


def test_search_policy_no_hit_returns_empty_list(tmp_path):
    index = _knowledge(tmp_path)
    r = dispatch_tool("search_policy", {"query": "量子计算机"},
                      SpyBackend(":memory:"), index)
    assert r["passages"] == []


def test_search_policy_validates_arguments(tmp_path):
    index = _knowledge(tmp_path)
    r = dispatch_tool("search_policy", {"query": "  "}, SpyBackend(":memory:"), index)
    assert r["error"] == "invalid_argument" and r["field"] == "query"
    r = dispatch_tool("search_policy", {"query": "价格", "top_k": 6},
                      SpyBackend(":memory:"), index)
    assert r["error"] == "invalid_argument" and r["field"] == "top_k"


def test_search_policy_truncates_long_passage_to_400_chars(tmp_path):
    long_doc = "# 长文\n\n## 大节\n\n" + "退货规则说明。" * 100 + "\n"
    (tmp_path / "long.md").write_text(long_doc, encoding="utf-8")
    index = KnowledgeIndex.build(tmp_path)
    r = dispatch_tool("search_policy", {"query": "退货"}, SpyBackend(":memory:"), index)
    text = r["passages"][0]["text"]
    assert len(text) == 401 and text.endswith("…")
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/Scripts/python -m pytest tests/test_tools.py -q`
Expected: 新用例 FAIL（`KeyError`/`unknown_tool`），registry 用例因数量不符 FAIL

- [ ] **Step 3: 实现工具**

`core/merchant_agent/tools.py`：

1. 模块 docstring 第 3 行「只有 4 个只读工具与 2 个「暂存提案」工具」改为「只有 5 个只读工具与 2 个「暂存提案」工具」。
2. imports 增加：

```python
from .knowledge import MAX_PASSAGE_CHARS, KnowledgeIndex
```

3. pydantic 参数模型（放在 `PromoArgs` 之后）：

```python
class SearchPolicyArgs(BaseModel):
    query: str = Field(min_length=1, pattern=r"\S")
    top_k: int = Field(default=3, ge=1, le=5)
```

4. handler（放在 `_sales_trend` 之后）：

```python
def _search_policy(a: SearchPolicyArgs, b: MerchantBackend,
                   knowledge: KnowledgeIndex) -> dict:
    passages = knowledge.search(a.query, a.top_k)
    return {"query": a.query, "passages": [
        {"doc": p.doc, "section": p.section,
         "text": p.text if len(p.text) <= MAX_PASSAGE_CHARS
         else p.text[:MAX_PASSAGE_CHARS] + "…",
         "score": p.score}
        for p in passages]}
```

5. `TOOLS` 末尾（`propose_promo_campaign` 之后）追加：

```python
    ToolSpec("search_policy", "检索平台规则与政策知识库（价格保护、退换货、大促报名、违规处罚、发票）。涉及规则/政策的问题必须先查再答，并在回答中标注出处。", SearchPolicyArgs, _search_policy),
```

6. `dispatch_tool` 签名与执行分支：

```python
def dispatch_tool(name: str, args: dict | str, backend: MerchantBackend,
                  knowledge: KnowledgeIndex | None = None) -> dict:
```

（原有 JSON 宽松解析与 `model_validate` 不变）执行段改为：

```python
    try:
        if name == "search_policy":
            if knowledge is None:
                return {"error": "tool_failed", "message": "知识库未初始化"}
            return spec.handler(parsed, backend, knowledge)
        return spec.handler(parsed, backend)
    except LookupError as e:
        return {"error": "not_found", "message": str(e)}
    except Exception as e:  # 工具内部异常回灌给模型，不中断整轮
        return {"error": "tool_failed", "message": f"{type(e).__name__}: {e}"}
```

- [ ] **Step 4: 提示词与技能同步（同一个提交，否则 test_prompt 红）**

`core/merchant_agent/prompt.py` `TEMPLATE`：

1. 硬性规则在 7 之后追加第 8 条：

```
8. 涉及平台规则/政策（价格保护、退换货、大促报名、违规处罚、发票）的问题，必须先调用 search_policy 再回答；回答标注出处（文档·章节）。检索未命中就直说"知识库没有相关规定"，禁止编造。政策条款不改变审批护栏的硬阈值。
```

2. 工具清单在 `sales_trend` 后追加一行：

```
- `search_policy`（query, top_k）：检索平台规则与政策知识库。涉及规则/政策的问题必须先查再答，并标注出处。
```

`skills/pricing_promo.md` 流程第 4 步「提交：…」前补一句：

```
   涉及大促报名条件、价格保护、退换货规则时，先调 `search_policy` 查政策，evidence 引用「文档·章节」。
```

`tests/test_prompt.py`：

1. `FIELD_TOKENS` 集合中加入 `"top_k"`。
2. 追加用例：

```python
def test_prompt_requires_policy_lookup_with_citation():
    text = build_system_prompt(SKILLS)
    assert "search_policy" in text
    assert "出处" in text
    assert "知识库没有相关规定" in text
```

- [ ] **Step 5: 跑相关测试再全量**

Run: `.venv/Scripts/python -m pytest tests/test_tools.py tests/test_prompt.py tests/test_knowledge.py -q`
Expected: 全 PASS；若 `test_prompt_is_compact` 失败（提示词 ≥ 6000 字符），压缩规则 8 中重复措辞而不是抬高断言上限。

Run: `.venv/Scripts/python -m pytest -q`
Expected: 全绿。

- [ ] **Step 6: 提交**

```bash
git add core/merchant_agent/tools.py core/merchant_agent/prompt.py skills/pricing_promo.md tests/test_tools.py tests/test_prompt.py
git commit -m "feat: 注册 search_policy 工具并加入政策先查再答规则"
```

---

### Task 3: Agent 注入 + `tool_result` SSE 事件 + 应用装配

**Files:**
- Modify: `core/merchant_agent/agent.py`（docstring、`__init__`、`_run_tool`、工具循环）
- Modify: `api/deps.py`（`KNOWLEDGE_DIR`、`default_knowledge`、`__all__`）
- Modify: `api/app.py`（`create_app` 签名与 `state.knowledge`）
- Modify: `api/chat.py`（构造 Agent 传 `knowledge=`）
- Test: `tests/test_agent.py`（新增 2 个用例）
- Test: `tests/test_api_chat.py`（新增 1 个用例、扩展装配断言）

**Interfaces:**
- Consumes: `dispatch_tool(..., knowledge=)`、`KnowledgeIndex`（Task 1/2）
- Produces: `Agent(backend, llm, system_prompt, *, knowledge=None, max_steps=8)`；事件 `{"type": "tool_result", "name": "search_policy", "citations": [{"doc","section"}]}`；`create_app(backend=None, llm=None, *, prompt=None, knowledge=None)`

- [ ] **Step 1: 写失败测试**

`tests/test_agent.py` 顶部 import 增加：

```python
from pathlib import Path

from core.merchant_agent.knowledge import KnowledgeIndex
```

追加：

```python
async def test_search_policy_emits_tool_result_with_citations(tmp_path):
    (tmp_path / "a.md").write_text(
        "# 价格保护\n\n## 保护期\n\n自签收之日起 15 天内可申请价格保护。\n",
        encoding="utf-8")
    index = KnowledgeIndex.build(tmp_path)
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "search_policy",
                          "arguments": {"query": "价格保护期"}}]}],
        [{"text": "价格保护期为 15 天（《价格保护》·保护期）"}],
    ])
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys", knowledge=index)
    msgs = []
    events = await collect(agent, msgs, "价格保护期多久")
    assert [e["type"] for e in events] == [
        "tool_call", "tool_result", "text_delta", "turn_complete"]
    assert events[1] == {"type": "tool_result", "name": "search_policy",
                         "citations": [{"doc": "价格保护", "section": "保护期"}]}
    tool_msg = [m for m in msgs if m["role"] == "tool"][0]
    assert json.loads(tool_msg["content"])["passages"][0]["section"] == "保护期"


async def test_non_policy_tools_do_not_emit_tool_result():
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "get_stock",
                          "arguments": {"skus": ["SKU-012"]}}]}],
        [{"text": "ok"}],
    ])
    agent = Agent(SQLiteMerchantBackend(":memory:"), llm, "sys")
    events = await collect(agent, [], "x")
    assert "tool_result" not in [e["type"] for e in events]
```

`tests/test_api_chat.py` 追加：

```python
async def test_chat_streams_tool_result_for_policy_search():
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "search_policy",
                          "arguments": {"query": "价格保护期"}}]}],
        [{"text": "价格保护期为 15 天"}],
    ])
    app, client = make_app(llm)
    async with client:
        resp = await client.post("/chat", json={"session_id": "k", "message": "价格保护期多久"})

    events = sse_events(resp.text)
    assert [e["type"] for e in events] == [
        "session", "tool_call", "tool_result", "text_delta", "turn_complete"]
    assert events[2] == {"type": "tool_result", "name": "search_policy",
                         "citations": [{"doc": "价格保护", "section": "保护期"}]}
    history = app.state.sessions["k"]
    assert [m["role"] for m in history] == ["user", "assistant", "tool", "assistant"]
```

并把 `test_create_app_wires_injected_dependencies` 改为注入 knowledge 并断言：

```python
async def test_create_app_wires_injected_dependencies():
    from pathlib import Path

    from core.merchant_agent.knowledge import KnowledgeIndex

    llm = ScriptedLLM([])
    backend = SQLiteMerchantBackend(":memory:")
    knowledge = KnowledgeIndex.build(Path(__file__).parent.parent / "knowledge")
    app = create_app(backend=backend, llm=llm, knowledge=knowledge)
    assert app.state.backend is backend
    assert app.state.llm is llm
    assert app.state.knowledge is knowledge
    assert "不得虚构" in app.state.system_prompt
    assert app.state.sessions == {}
    assert app.state.busy == {}
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/Scripts/python -m pytest tests/test_agent.py tests/test_api_chat.py -q`
Expected: 新用例 FAIL（`Agent.__init__` 不接受 `knowledge`；`create_app` 不接受 `knowledge`；流里没有 `tool_result`）

- [ ] **Step 3: 改 Agent**

`core/merchant_agent/agent.py`：

1. import 增加 `from .knowledge import KnowledgeIndex`。
2. `__init__` 签名改为（`max_steps` 保持关键字兼容，既有 `max_steps=N` 调用不受影响）：

```python
    def __init__(self, backend: MerchantBackend, llm: LLMClient,
                 system_prompt: str, *, knowledge: KnowledgeIndex | None = None,
                 max_steps: int = 8):
        self.backend = backend
        self.llm = llm
        self.system_prompt = system_prompt
        self.knowledge = knowledge
        self.max_steps = max_steps
```

3. `_run_tool` 传知识库：

```python
            return dispatch_tool(call["name"], call["arguments"], self.backend,
                                 self.knowledge)
```

4. 工具结果落历史后的事件（`change_proposal` 分支之后追加 `elif`）：

```python
                    if "change_id" in result:
                        yield {"type": "change_proposal", "change": result}
                    elif call["name"] == "search_policy" and "passages" in result:
                        # 只带标题不带全文：前端只需要渲染引用 chip
                        yield {"type": "tool_result", "name": "search_policy",
                               "citations": [{"doc": p["doc"], "section": p["section"]}
                                             for p in result["passages"]]}
```

5. 模块 docstring 事件清单补一行：

```
- `{"type": "tool_result", "name": str, "citations": [{doc, section}]}`：检索命中的引用标题；
```

- [ ] **Step 4: 装配（deps / app / chat）**

`api/deps.py`：

```python
from core.merchant_agent.knowledge import KnowledgeIndex
```

`__all__` 增加 `"KNOWLEDGE_DIR"`、`"default_knowledge"`；并追加：

```python
KNOWLEDGE_DIR = ROOT / "knowledge"


def default_knowledge() -> KnowledgeIndex:
    return KnowledgeIndex.build(KNOWLEDGE_DIR)
```

`api/app.py`：import 改为 `from api.deps import default_backend, default_knowledge, default_llm, system_prompt`；签名：

```python
def create_app(backend=None, llm=None, *, prompt: str | None = None,
               knowledge=None) -> FastAPI:
```

`app.state.system_prompt` 之后加：

```python
    app.state.knowledge = knowledge if knowledge is not None else default_knowledge()
```

`api/chat.py` 构造 Agent 处：

```python
    agent = Agent(state.backend, state.llm, state.system_prompt,
                  knowledge=state.knowledge)
```

- [ ] **Step 5: 跑测试确认通过**

Run: `.venv/Scripts/python -m pytest tests/test_agent.py tests/test_api_chat.py -q`
Expected: 全 PASS

Run: `.venv/Scripts/python -m pytest -q`
Expected: 全绿（chat 相关旧用例会因 `create_app` 默认构建真实 `knowledge/` 而多读 5 个小文件，仍全离线）。

- [ ] **Step 6: 提交**

```bash
git add core/merchant_agent/agent.py api/deps.py api/app.py api/chat.py tests/test_agent.py tests/test_api_chat.py
git commit -m "feat: Agent 注入知识库并新增 tool_result SSE 事件"
```

---

### Task 4: 前端引用 chip + 重新构建 `web/`

**Files:**
- Modify: `frontend/src/views/Chat.vue`（消息对象 `citations`、事件分支、模板）
- Modify: `frontend/src/styles.css`（`.cite-strip` / `.cite-chip`）
- Test: `tests/test_web.py`（bundle 断言追加）
- Rebuild: `web/index.html`、`web/assets/*`（`npm run build` 生成）

**Interfaces:**
- Consumes: SSE `tool_result` 事件（Task 3）
- Produces: 构建产物包含 `tool_result` 事件分支与 `cite-chip` 样式类

- [ ] **Step 1: 先改失败测试**

`tests/test_web.py` 的 `test_bundle_wires_chat_approval_and_insight_endpoints` 末尾追加：

```python
    # RAG：引用事件类型与引用 chip 样式类都必须出现在产物里
    assert "tool_result" in text
    assert "cite-chip" in text
```

Run: `.venv/Scripts/python -m pytest tests/test_web.py -q`
Expected: 该用例 FAIL（旧 bundle 无这些字符串）

- [ ] **Step 2: 改 Chat.vue**

1. `send()` 里 assistant 初始化：

```js
  const assistant = {
    role: 'assistant', text: '', tools: [], proposals: [], citations: [],
    error: '', done: false,
  }
```

2. `onEvent` 的 switch 在 `change_proposal` 分支后加：

```js
          case 'tool_result':
            assistant.citations.push(...(event.citations || []))
            break
```

3. 模板：`<div v-if="m.tools.length" class="tool-strip">…</div>` 之后插入：

```html
              <div v-if="m.citations.length" class="cite-strip">
                <span v-for="(c, i) in m.citations" :key="i" class="cite-chip">
                  {{ c.doc }} · {{ c.section }}
                </span>
              </div>
```

- [ ] **Step 3: 加样式**

`frontend/src/styles.css` 的 `.tool-chip b` 之后追加：

```css
.cite-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 8px;
}

.cite-chip {
  font-size: 12px;
  color: #6d4bd8;
  background: #f3efff;
  border: 1px solid #e4dbff;
  border-radius: 999px;
  padding: 2px 10px;
}
```

- [ ] **Step 4: 构建并跑测试**

Run: `cd frontend && npm run build`
Expected: `✓ built`，`web/assets/` 出现新 hash 文件（`emptyOutDir` 会清掉旧文件）

Run: `.venv/Scripts/python -m pytest tests/test_web.py -q`
Expected: 全 PASS

Run: `.venv/Scripts/python -m pytest -q`
Expected: 全绿

- [ ] **Step 5: 提交**

```bash
git add frontend/src/views/Chat.vue frontend/src/styles.css tests/test_web.py web/
git commit -m "feat: 对话页渲染知识引用 chip 并重建 web 产物"
```

---

### Task 5: Eval 用例 + README + 浏览器验收

**Files:**
- Modify: `evals/cases.yaml`（+2 条政策用例）
- Modify: `evals/runner.py`（`__main__` 注入知识库）
- Modify: `README.md`（知识库章节、目录结构行）
- Test: `tests/test_readme.py`（追加 2 个断言）

**Interfaces:**
- Consumes: 全部前序任务；真实语料中的确定事实（`15 天`、`5000`）

- [ ] **Step 1: 先改失败测试**

`tests/test_readme.py` 的 `test_readme_covers_required_sections` 追加：

```python
    # RAG：知识库章节与目录行必须留在正文里
    assert "知识库" in text
    assert "knowledge/" in text
```

Run: `.venv/Scripts/python -m pytest tests/test_readme.py -q`
Expected: FAIL（README 尚无「知识库」）

- [ ] **Step 2: 补 eval 用例与 runner**

`evals/cases.yaml` 末尾追加：

```yaml
- id: policy-price-protection
  input: "价格保护期是多久？"
  expect_tools: ["search_policy"]
  expect_facts: ["15 天"]
- id: policy-campaign-conditions
  input: "报名大促有什么条件？"
  expect_tools: ["search_policy"]
  expect_facts: ["5000"]
```

`evals/runner.py` 的 `__main__` 块：

1. import 增加 `from core.merchant_agent.knowledge import KnowledgeIndex`。
2. `prompt = ...` 之后加：

```python
        knowledge = KnowledgeIndex.build(Path(__file__).parent.parent / "knowledge")
```

3. `run_cases` 的 lambda 改为：

```python
            cases, lambda: Agent(SQLiteMerchantBackend(":memory:"), llm, prompt,
                                 knowledge=knowledge))
```

- [ ] **Step 3: 改 README**

在 `## 审批护栏` 之前加一节：

```markdown
## 知识库（RAG）

`knowledge/` 下是平台规则与政策语料（价格保护、退换货、大促活动、违规处罚、发票结算），
按 `##` 分节成块。检索是纯 Python 的 BM25（中文二字组切分），零依赖、结果确定；
接口收在 `KnowledgeIndex.build/search`，以后换向量检索不动调用方。

Agent 通过只读工具 `search_policy(query, top_k)` 查知识库（top_k 默认 3、上限 5，
单段正文截断到 400 字）。提示词规则要求：政策类问题先查再答、回答标注「文档·章节」
出处；未命中就如实说"知识库没有相关规定"。对话页会把命中的章节渲染成引用 chip。

新增知识：往 `knowledge/` 放一个带 `# 标题` + `## 章节` 的 Markdown，重启即生效，
不用改代码。注意：知识库只影响"怎么说、能不能报名"，**不改变审批护栏的硬阈值**。
```

目录结构表：

1. `core/merchant_agent/` 行改为：`领域模型、Backend 协议、工具契约、Agent 循环、审批护栏、知识检索（BM25）`
2. `skills/` 行之后加：`| `knowledge/` | 平台政策语料（RAG 检索源，按 `##` 分节，改文件即改知识） |`

- [ ] **Step 4: 跑测试**

Run: `.venv/Scripts/python -m pytest -q`
Expected: 全绿

- [ ] **Step 5: 真实模型浏览器验收**

1. 起验证服务器（Git Bash，临时 8014 端口 + scratch DB）：

```bash
cd /c/Users/32975/Documents/Qoder/2026-12-02/821a732c
set -a && . ./.env && set +a
export MERCHANT_DB_PATH="$PWD/.superpowers/sdd/2026-12-02-merchant-copilot/ragcheck.db"
.venv/Scripts/python -m uvicorn api.app:create_app --factory --host 127.0.0.1 --port 8014 &
```

2. 浏览器打开 `http://127.0.0.1:8014/?v=<时间戳>#/chat`，依次验证：
   - 问「价格保护期多久」→ 工具 chip `search_policy`、引用 chip「价格保护 · 保护期」、回答含 15 天且标注出处；
   - 问「报名大促有什么条件」→ 先 `search_policy`，回答含库存 50 件 / 预算 5000 元等条件；
   - 问「退货超过 100 次怎么处理」→ 如实说知识库没有相关规定，不编造；
   - 既有路径不回归：提一个调价 → 审批中心通过 → 回对话页卡片显示已通过。
3. 停止 8014 进程、删除 `ragcheck.db`。

（PowerShell 等价做法：`$env:MERCHANT_DB_PATH="..."; .venv\Scripts\python -m uvicorn api.app:create_app --factory --reload --port 8000 --env-file .env`）

- [ ] **Step 6: 提交并推送**

```bash
git add evals/cases.yaml evals/runner.py README.md tests/test_readme.py
git commit -m "docs: 知识库章节与 eval 政策用例；runner 注入检索索引"
git push origin main
```

---

## 自检记录（写计划时已核对）

- 规格覆盖：语料/分块/BM25 → Task 1；工具与提示词 → Task 2；Agent/SSE/装配 → Task 3；前端 → Task 4；eval/README/验收 → Task 5。spec §10 错误表逐项落在 Task 1（加载校验）、Task 2（参数与未注入）、Task 3（流不中断）。
- 已知耦合点：
  - `tests/test_tools.py::test_registry_excludes_write_effect_tools` 断言工具数与集合，Task 2 同步改；
  - `tests/test_prompt.py` 三个「提示词必须覆盖工具」类用例要求 prompt 与 `skills/pricing_promo.md` 同提交更新；
  - `tests/test_prompt.py::FIELD_TOKENS` 必须收录 `top_k`，否则反引号校验误报；
  - `test_prompt_is_compact` 上限 6000 字符，规则 8 需精炼。
- 类型一致：`Passage(doc, section, text, score)`、工具结果 `{query, passages:[{doc,section,text,score}]}`、事件 `{type:tool_result, name, citations:[{doc,section}]}` 三段命名一致。
