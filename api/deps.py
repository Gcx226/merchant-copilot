"""应用装配的默认依赖：只在 `create_app` 未显式注入时才构造。

测试永远走显式注入（`:memory:` 后端 + ScriptedLLM），这里只服务生产默认值，
且全部由环境变量驱动，不硬编码任何密钥或路径：

- `MERCHANT_DB_PATH`：SQLite 文件路径，缺省 `merchant.db`（相对进程 CWD）；
- `MERCHANT_LLM_MODEL` / `OPENAI_API_KEY` / `OPENAI_BASE_URL`：见
  `core.merchant_agent.llm.OpenAIChatClient`（构造不要求环境变量就绪）。
"""

import os
from pathlib import Path

from adapters.sqlite.backend import SQLiteMerchantBackend
from core.merchant_agent.llm import OpenAIChatClient
from core.merchant_agent.prompt import build_system_prompt

__all__ = ["DEFAULT_DB_PATH", "ROOT", "SKILLS_DIR", "default_backend", "default_llm",
           "system_prompt"]

ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT / "skills"

DEFAULT_DB_PATH = "merchant.db"


def default_backend() -> SQLiteMerchantBackend:
    """按环境变量打开 SQLite。

    构造即建表并幂等写入种子数据（`init_db` + `ensure_seeded`），
    因此不需要额外的 lifespan/startup 钩子，注入的测试后端也走同一条路径。
    """
    return SQLiteMerchantBackend(os.getenv("MERCHANT_DB_PATH", DEFAULT_DB_PATH))


def default_llm() -> OpenAIChatClient:
    return OpenAIChatClient()


def system_prompt() -> str:
    return build_system_prompt(SKILLS_DIR)
