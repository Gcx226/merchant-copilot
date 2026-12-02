"""应用工厂：后端与 LLM 都可注入，测试永不碰网络或真实库文件。

生产启动：`uvicorn api.app:create_app --factory`
——刻意不在模块级建 app：那会在任何 `import api.app`（包括测试收集）时
就按默认路径落一个 merchant.db 文件。
"""

from fastapi import FastAPI

from api import changes, chat
from api.deps import default_backend, default_llm, system_prompt

__all__ = ["create_app"]


def create_app(backend=None, llm=None, *, prompt: str | None = None) -> FastAPI:
    """装配 FastAPI 应用。

    显式入参优先于环境变量默认值；默认后端在构造时即建表并幂等播种
    （`SQLiteMerchantBackend.__init__`），故注册表里不需要额外的启动钩子。
    """
    app = FastAPI(title="merchant-copilot")
    app.state.backend = backend if backend is not None else default_backend()
    app.state.llm = llm if llm is not None else default_llm()
    app.state.system_prompt = prompt if prompt is not None else system_prompt()
    # 进程内会话表：session_id -> 完整 OpenAI 契约消息历史（本期不持久化）
    app.state.sessions = {}
    # session_id -> 该会话上一轮的开始时间戳（time.monotonic）。只存时间戳、不存
    # 生成器：同会话并发靠「时间戳 + TTL」判定，端点 finally 里清槽，过期即视为空闲
    app.state.busy = {}
    # session_id -> (该轮开始时间戳, 该轮的 SSE 生成器)。生成器必须攒着：
    # 被硬断开丢下的那一轮只有显式 aclose 才会补齐工具回复，否则会在某个 GC
    # 时刻补写，与下一次开跑前的历史修复撞车、补出重复的 tool_call_id。
    app.state.turns = {}
    app.include_router(chat.router)
    # 审批路由单独挂载：它是唯一能触发生效的 HTTP 路径，与 /chat 的职责严格分离
    app.include_router(changes.router)
    return app
