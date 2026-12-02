"""离线冒烟：用脚本化 LLM 跑「查询 → 提案 → 审批」闭环，不消耗 token。

不是测试（断言失败也算失败，退出码非零），而是给人看的一遍可读回放：
把事件流原样打印出来，最后确认价格真的改了、并打出 `smoke ok`。
用 `:memory:` 库，不落盘、不碰 `.env`、不发任何网络请求。
"""

import asyncio
import sys
from pathlib import Path

# 从任意 CWD 调用都能 import 到仓库内的包：本文件在 scripts/ 下，父目录即仓库根。
# 刻意不做成可安装的包（无 __init__.py），冒烟脚本不参与分发。
sys.path.insert(0, str(Path(__file__).parent.parent))

from adapters.sqlite.backend import SQLiteMerchantBackend
from core.merchant_agent.agent import Agent
from tests.fakes import ScriptedLLM


async def main() -> None:
    backend = SQLiteMerchantBackend(":memory:")
    # 9 折：落在护栏内（≥ 7 折），量取标价而非当前价，现货与日均与种子一致
    price = round(backend.get_product("SKU-012").list_price * 0.9, 2)
    llm = ScriptedLLM([
        [{"tool_calls": [{"id": "t1", "name": "propose_price_change", "arguments": {
            "sku": "SKU-012", "new_price": price, "rationale": "库存 48 件、近 10 天日销 20+",
            "evidence": ["on_hand=48", "近7天日均=21"]}}]}],
        [{"text": "已提交调价提案，待人工审批。"}],
    ])
    agent = Agent(backend, llm, "你是商家运营助手。")
    async for event in agent.stream_turn([], "SKU-012 库存积压，给个降价方案"):
        print(event)

    pending = backend.list_changes("pending")
    assert len(pending) == 1, "应产生 1 条待审批变更"
    # 提案只是暂存：审批前价格必须还没动，否则「需人工审批」就是空话
    assert backend.get_product("SKU-012").current_price != price, "审批前价格不应已改"
    backend.apply_change(pending[0].id, "ops@acme")
    assert backend.get_product("SKU-012").current_price == price, "审批后价格应更新"
    print("审批后当前价：", backend.get_product("SKU-012").current_price)
    print("smoke ok")


if __name__ == "__main__":
    asyncio.run(main())
