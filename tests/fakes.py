"""测试替身：零 token、零网络的脚本化 LLM。

`ScriptedLLM` 与 `OpenAIChatClient` 实现同一个 `LLMClient` 协议：按脚本逐轮回放
chunk（文本或工具调用），并记录每次收到的 messages / tools，便于断言
「Agent 到底把什么交给了模型」。
"""

import copy

__all__ = ["ScriptedLLM"]


class ScriptedLLM:
    """按脚本回放 chunk 的测试替身，零 token 成本。"""

    def __init__(self, turns: list[list[dict]]):
        self._turns = [list(turn) for turn in turns]
        self.calls = 0
        # 记录每次请求的入参（深拷贝，避免调用方后续原地改写 dict 后追溯失真）
        self.received: list[dict] = []

    async def stream_chat(self, messages, tools):
        self.calls += 1
        self.received.append(copy.deepcopy({"messages": list(messages), "tools": tools}))
        turn = self._turns.pop(0) if self._turns else []
        for chunk in turn:
            yield chunk
