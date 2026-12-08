"""自研 ReAct 循环：模型 ↔ 工具往复，直到模型不再要求调用工具。

一轮对话的消息形状严格按 OpenAI 契约回灌，便于换任何兼容模型：
- user 消息追加到传入的 `messages`（会话历史，调用方持有并跨轮保存）；
- 有工具调用时追加 `assistant(tool_calls)`，再按调用顺序追加一条 `role:"tool"`；
- 没有工具调用的那一轮，正文作为最终 assistant 消息落历史。

事件流（`stream_turn` 逐步 yield，SSE 层原样序列化，故只放 JSON 原生类型）：
- `{"type": "text_delta", "text": str}`：增量文本，边到边吐，不缓冲；
- `{"type": "tool_call", "name": str, "arguments": dict}`：开始执行某条工具调用；
- `{"type": "change_proposal", "change": dict}`：工具暂存了待审批提案；
- `{"type": "tool_result", "name": str, "citations": [{doc, section}]}`：检索命中的引用标题
  （只带标题不带全文；仅在 `search_policy` 成功返回 `passages` 时发，工具错误不发）；
- `{"type": "memory_saved", "content": str, "category": str, "duplicate": bool}`：
  刚写入一条长期记忆（仅 `save_memory` 成功时发；重复写也发，`duplicate` 标示）；
- `{"type": "error", "message": str}`：仅用于「触顶步数」等流程性提示；
- `{"type": "turn_complete", "reason": "end_turn" | "max_steps"}`：本轮结束。

工具失败不抛异常：`dispatch_tool` 的结构化错误 dict 就是回灌给模型的内容，
只有 `max_steps` 次模型调用都还在要工具时才收尾，并显式告知「已触顶」。

历史的三条硬约束（一旦违反，下一轮请求就是不合法的 OpenAI 历史）：
- assistant(tool_calls) 之后必须逐条配对 `role:"tool"`：调用方中途 `aclose()`
  会打断逐条回灌，故用 `answered` 集合 + `finally` 补齐 `interrupted` 占位回复；
- 工具结果一律经 `_dumps`（`default=str`）序列化，非 JSON 原生值不会拖垮整轮；
- 触顶时先落一条 assistant 说明再收尾，历史不会停在悬空的 tool 消息上。
"""

import json
from typing import AsyncIterator

from .backend import MerchantBackend
from .knowledge import KnowledgeIndex
from .llm import LLMClient
from .memory import MemoryStore
from .tools import TOOL_SCHEMAS, dispatch_tool

__all__ = ["Agent"]

# 中断时补写的 tool 回复：措辞固定，便于调用方与前端识别「结果缺失」而非工具报错
_INTERRUPTED_TOOL_CONTENT = {"error": "interrupted",
                             "message": "本轮被中断，工具结果缺失"}


def _dumps(payload) -> str:
    """历史里所有 JSON 字符串的统一出口：`default=str` 兜底非原生值（如 datetime）。"""
    return json.dumps(payload, ensure_ascii=False, default=str)


class Agent:
    def __init__(self, backend: MerchantBackend, llm: LLMClient,
                 system_prompt: str, *, knowledge: KnowledgeIndex | None = None,
                 memory_store: MemoryStore | None = None, max_steps: int = 8):
        self.backend = backend
        self.llm = llm
        self.system_prompt = system_prompt
        self.knowledge = knowledge
        self.memory_store = memory_store
        # max_steps 数的是「模型调用次数」，不是工具调用次数：
        # 单次模型调用可以带回多条工具调用，仍只算一步。
        self.max_steps = max_steps

    def _run_tool(self, call: dict) -> dict:
        """执行单条工具调用；连措辞外的意外异常也转成结构化错误，绝不打断整轮。"""
        try:
            return dispatch_tool(call["name"], call["arguments"], self.backend,
                                 knowledge=self.knowledge, memory_store=self.memory_store)
        except Exception as e:  # dispatch_tool 已吞掉全部预期异常，这里是最后一道兜底
            return {"error": "tool_failed", "message": f"{type(e).__name__}: {e}"}

    async def stream_turn(self, messages: list[dict],
                          user_input: str) -> AsyncIterator[dict]:
        messages.append({"role": "user", "content": user_input})

        for _ in range(self.max_steps):
            # 每步重建请求体：system 恒在首条，其余就是 messages 的当前快照，
            # 不维护第二份可漂移的历史副本。
            api_messages = [{"role": "system", "content": self.system_prompt}, *messages]

            text_parts: list[str] = []
            tool_calls: list[dict] = []
            async for chunk in self.llm.stream_chat(api_messages, TOOL_SCHEMAS):
                if chunk.get("text"):
                    text_parts.append(chunk["text"])
                    # 立刻 yield：前端能看到逐字输出，而不是整轮结束才一次性出现
                    yield {"type": "text_delta", "text": chunk["text"]}
                if chunk.get("tool_calls"):
                    tool_calls.extend(chunk["tool_calls"])

            text = "".join(text_parts)
            if not tool_calls:
                messages.append({"role": "assistant", "content": text})
                yield {"type": "turn_complete", "reason": "end_turn"}
                return

            messages.append({
                "role": "assistant",
                # 带 tool_calls 的 assistant 消息允许 content 为 null
                "content": text or None,
                "tool_calls": [
                    {"id": call["id"], "type": "function",
                     "function": {"name": call["name"],
                                  "arguments": _dumps(call["arguments"])}}
                    for call in tool_calls
                ],
            })

            # 已回灌过 tool 回复的 call id。assistant(tool_calls) 一旦落历史，
            # 每个 id 都必须有配对回复，否则下一轮请求根本不合法——所以哪怕
            # 调用方在 yield 点 aclose()/取消，也要在 finally 里补齐。
            answered: set[str] = set()
            try:
                for call in tool_calls:
                    yield {"type": "tool_call", "name": call["name"],
                           "arguments": call["arguments"]}
                    result = self._run_tool(call)
                    # 先落历史再 yield 提案：提案意味着变更已在库里暂存成功，
                    # 若调用方恰在 change_proposal 处取消，历史里必须是这份真实结果；
                    # 补成 interrupted 反而会让模型下一轮以为没成功、重复暂存一份。
                    messages.append({
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": _dumps(result),
                    })
                    answered.add(call["id"])
                    if "change_id" in result:
                        yield {"type": "change_proposal", "change": result}
                    elif call["name"] == "search_policy" and "passages" in result:
                        # 只带标题不带全文：前端只需要渲染引用 chip
                        yield {"type": "tool_result", "name": "search_policy",
                               "citations": [{"doc": p["doc"], "section": p["section"]}
                                             for p in result["passages"]]}
                    elif call["name"] == "save_memory" and "id" in result:
                        yield {"type": "memory_saved",
                               "content": result["content"],
                               "category": result["category"],
                               "duplicate": result["duplicate"]}
            finally:
                # 不用 except 捕获：GeneratorExit/取消照常向上传播，这里只补历史。
                for call in tool_calls:
                    if call["id"] in answered:
                        continue
                    messages.append({
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": _dumps(_INTERRUPTED_TOOL_CONTENT),
                    })

        # 触顶：先落一条 assistant 说明，历史不挂在悬空的 tool 消息上；
        # 再给流程性提示事件，最后以 max_steps 收尾。
        notice = f"已达到最大步数（{self.max_steps}），本轮到此结束。"
        messages.append({"role": "assistant", "content": notice})
        yield {"type": "error",
               "message": f"已达到最大步数（{self.max_steps}），本轮在此收尾；"
                          f"结论可能不完整，建议缩小问题范围或拆分后再问。"}
        yield {"type": "turn_complete", "reason": "max_steps"}
