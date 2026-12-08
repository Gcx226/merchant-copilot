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
