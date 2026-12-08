"""应用工厂：后端与 LLM 都可注入，测试永不碰网络或真实库文件。

生产启动：`uvicorn api.app:create_app --factory`
——刻意不在模块级建 app：那会在任何 `import api.app`（包括测试收集）时
就按默认路径落一个 merchant.db 文件。

静态后台页挂在 `/`（`web/index.html`，无构建步骤）。挂载放在最后：Starlette
按注册顺序匹配，先注册的 API 路由（`/chat`、`/changes`、`/docs`…）先命中，
静态挂载只兜住剩下的路径，不会把 API 吞掉。
"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from api import changes, chat, insights
from api.deps import default_backend, default_knowledge, default_llm, system_prompt

__all__ = ["WEB_DIR", "create_app"]

# 仓库根的 web/：随源码分发，与 api/ 同级。目录缺失时 `StaticFiles` 在装配阶段
# 就报错（而不是启动成功却静默 404）——打包成 wheel 若要带页面，需另行把 web/
# 纳入数据文件；本期按「从源码跑」交付（见 README 的启动命令）。
WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def create_app(backend=None, llm=None, *, prompt: str | None = None,
               knowledge=None) -> FastAPI:
    """装配 FastAPI 应用。

    显式入参优先于环境变量默认值；默认后端在构造时即建表并幂等播种
    （`SQLiteMerchantBackend.__init__`），故注册表里不需要额外的启动钩子。
    `knowledge` 同理：不注入就构建仓库 `knowledge/`（纯本地、离线毫秒级）。
    """
    app = FastAPI(title="merchant-copilot")
    app.state.backend = backend if backend is not None else default_backend()
    app.state.llm = llm if llm is not None else default_llm()
    app.state.system_prompt = prompt if prompt is not None else system_prompt()
    # 检索索引只读且确定性：整个进程共用一份，按会话各建一份纯属浪费
    app.state.knowledge = knowledge if knowledge is not None else default_knowledge()
    # 进程内会话表：session_id -> 完整 OpenAI 契约消息历史（本期不持久化）
    app.state.sessions = {}
    # session_id -> 该会话上一轮的开始时间戳（time.monotonic）。只存时间戳、不存
    # 生成器：同会话并发靠「时间戳 + TTL」判定，端点 finally 里清槽，过期即视为空闲
    app.state.busy = {}
    # session_id -> (该轮开始时间戳, 该轮的 SSE 生成器)。生成器必须攒着：
    # 被硬断开丢下的那一轮只有显式 aclose 才会补齐工具回复，否则会在某个 GC
    # 时刻补写，与下一次开跑前的历史修复撞车、补出重复的 tool_call_id。
    app.state.turns = {}

    # 存活探针：不碰后端与 LLM，只回报进程可服务。注册在静态挂载之前
    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(chat.router)
    # 审批路由单独挂载：它是唯一能触发生效的 HTTP 路径，与 /chat 的职责严格分离
    app.include_router(changes.router)
    # 只读经营视图：概览页的 KPI / 商品 / 趋势，全部为纯查询
    app.include_router(insights.router)
    # 后台单页必须最后挂：挂 "/" 会兜住所有未匹配路径
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app
