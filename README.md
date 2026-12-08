# merchant-copilot

电商商家运营 Agent：查经营数据、发现库存风险、拟调价与促销方案。**所有写操作需人工审批后生效。**

## 快速开始

```bash
python -m venv .venv
.venv/Scripts/pip install -e ".[dev]"     # Windows
cp .env.example .env                       # 填入 OPENAI_API_KEY / OPENAI_BASE_URL
.venv/Scripts/python -m uvicorn api.app:create_app --factory --reload --port 8000 --env-file .env
```

打开 http://localhost:8000 使用后台，四个页面：

- **经营概览**（`#/`）：KPI 卡、30 天销量/营收趋势、库存风险榜（断货 < 14 天 / 滞销 > 60 天）、
  高退货率 SKU、商品明细（服务端分页搜索）；
- **对话参谋**（`#/chat`）：与 Agent 流式对话，工具调用以 chip 展示，知识检索命中的章节
  经 `tool_result` 事件渲染成引用 chip，提案卡片内联渲染
  （切换页面不丢会话，卡片状态与审批结果同步）；左侧「历史会话」栏可新建、切换、删除会话；
- **审批中心**（`#/approvals`）：按状态筛选提案、展开看理由/证据/参数、通过或驳回（驳回必填原因），
  护栏拦截的违规项在弹窗内逐条列出；
- **长期记忆**（`#/memories`）：查看模型在对话中记住的商家偏好/事实/约束，可删除；

`--env-file .env` 不能省：代码只用 `os.getenv` 读环境（`core/merchant_agent/llm.py`、`api/deps.py`），
**没有任何自动加载 `.env` 的逻辑**；`uvicorn[standard]` 自带 python-dotenv，靠这个开关把文件喂给进程。
`.env` 里的四个字段以仓库根的 `.env.example` 为准：
`OPENAI_BASE_URL` / `OPENAI_API_KEY` / `MERCHANT_LLM_MODEL` / `MERCHANT_DB_PATH`。

`MERCHANT_DB_PATH` 不设时回落到 `merchant.db`（相对进程 CWD，见 `api/deps.py` 的
`DEFAULT_DB_PATH`）；`.env.example` 给的是 `data/merchant.db`，`data/` 目录不存在时
由 `adapters/sqlite/db.py` 自动创建，不必手工 mkdir。

POSIX（macOS / Linux）用户把它换成虚拟环境激活后的裸 `python` / `pip` 即可：
`source .venv/bin/activate`，然后同一条 `python -m uvicorn ... --env-file .env`。

离线冒烟（脚本化 LLM，不调用真实模型、零 token）：

```bash
.venv/Scripts/python scripts/smoke.py
```

跑通会打印完整的事件流（`tool_call` → `change_proposal` → `text_delta` → `turn_complete`）、
审批后的当前价，最后一行是 `smoke ok`，退出码 0；断言失败则非零退出。

测试：

```bash
.venv/Scripts/python -m pytest            # 245 passed
```

### 切换模型

`OPENAI_BASE_URL` + `MERCHANT_LLM_MODEL` 决定用哪家服务，代码不动——这些服务都讲 OpenAI 兼容协议：

| 服务 | `OPENAI_BASE_URL` | `MERCHANT_LLM_MODEL` |
|---|---|---|
| DeepSeek | `https://api.deepseek.com` | `deepseek-chat` |
| 通义千问（DashScope 兼容模式） | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` |
| OpenAI | `https://api.openai.com/v1` | `gpt-4o-mini` |
| 本地 Ollama | `http://localhost:11434/v1` | 本地已拉取的模型名，如 `qwen2.5:7b` |

`MERCHANT_LLM_MODEL` 不填时默认 `deepseek-chat`。**Ollama 也必须给一个非空的假
`OPENAI_API_KEY`**（随便写，如 `ollama`）：OpenAI SDK 在 key 为空时直接拒建客户端，
本地服务根本不校验 key，但 SDK 这一关过不去。

## 架构

```
浏览器 ──POST /chat──▶ FastAPI ──▶ Agent(自研 ReAct 循环)
                                     │  ├─ tools.dispatch_tool ──▶ Backend 只读查询
                                     │  ├─ save_memory ──▶ memories(软状态，人工可删)
                                     │  └─ propose_* ──▶ Backend.stage_change ──▶ changes(pending)
                                     ▼
                               SSE 事件流（text_delta / tool_call / tool_result / change_proposal / memory_saved / turn_complete）
浏览器 ──POST /changes/{id}/approve──▶ 护栏 ──▶ Backend.apply_change ──▶ audit_log
```

关键隔离：`apply_change` 不在工具注册表中，模型无调用途径。

`tool_result` 只由 `search_policy` 触发，内容是检索命中的引用（`{doc, section}`），
前端据此渲染引用 chip；其余工具不发这个事件。

只读经营视图走独立接口（`api/insights.py`，全部 `async def` 且无 await——共享 SQLite 连接
不能被扔进线程池并发访问）：`GET /api/overview`、`GET /api/products?q=&limit=&offset=`、
`GET /api/sales/trend?days=`。会话管理走 `api/conversations.py`：
`GET /api/conversations?limit=`、`GET /api/conversations/{id}`、`DELETE /api/conversations/{id}`。
`/chat` 与 `/changes` 契约不变。

## 前端

源码在 `frontend/`（Vue 3 `<script setup>` + Vite + Element Plus + ECharts，路由用 hash 模式，
不需要服务端 SPA 回退）。构建产物输出到 `web/` 并**随仓库提交**——启动仍然只有
`python -m uvicorn ...` 一条命令，不需要 Node 环境。

```bash
cd frontend
npm ci
npm run build      # 产物写入 ../web（emptyOutDir，会清掉上一版 assets）
```

改前端后记得重新 build 再启动，否则 `/` 仍是上一版产物。开发模式：

```bash
cd frontend
npm run dev        # Vite dev server，/chat 与 /api 代理到 127.0.0.1:8000
```

后端需先在 8000 端口起好。`node_modules` 不入库（见 `.gitignore`），首次克隆后跑 `npm ci`。

## 知识库（RAG）

`knowledge/` 下是平台规则与政策语料（价格保护、退换货、大促活动、违规处罚、发票结算），
按 `##` 分节成块。检索是纯 Python 的 BM25（中文二字组切分），零依赖、结果确定；
接口收在 `KnowledgeIndex.build/search`，以后换向量检索不动调用方。

Agent 通过只读工具 `search_policy(query, top_k)` 查知识库（top_k 默认 3、上限 5，
单段正文截断到 400 字）。提示词规则要求：政策类问题先查再答、回答标注「文档·章节」
出处；未命中就如实说"知识库没有相关规定"。对话页会把命中的章节渲染成引用 chip。

新增知识：往 `knowledge/` 放一个带 `# 标题` + `## 章节` 的 Markdown，重启即生效，
不用改代码。注意：知识库只影响"怎么说、能不能报名"，**不改变审批护栏的硬阈值**。

## 长期记忆

对话中模型判断用户透露了**稳定的商家偏好 / 事实 / 约束**（如「我们店主打户外用品」
「价格不接受到 8 折以下」）时，会调用 `save_memory` 写入本地 `memories` 表；
之后每轮对话自动带上最近 20 条 / 800 字的记忆段，**重启服务仍然有效**。

- 记忆写入不经过审批（它是软状态，不改变商品与价格）；但模型**没有删除工具**，
  只能在「长期记忆」页人工删除（软删除留痕）。
- 重复内容不会重复落库；模型也会被告知先看已有记忆再决定要不要写。
- 记忆内容不参与护栏判定，不能成为绕过审批阈值的理由。
- 想看它记了什么：打开 `#/memories`；删除后下一轮对话即不再包含该条。

## 会话列表

对话历史按会话落在 SQLite 的 `conversations` 表里（整份 OpenAI 契约消息存 JSON），
**重启服务后仍可恢复**。对话页左侧「历史会话」栏展示最近 50 个会话
（标题取首条用户提问，超过 24 字截断），可新建、切换、悬停删除。

- 内存里的 `app.state.sessions` 只是缓存；每轮结束写回库，缓存丢失时从库重新载入。
- 删除是硬删除。若删除时该会话还有一轮回复在跑，墓碑标记会阻止这轮结束时把它写回来；
  再次用同一个会话 id 提问则重新建行。
- 重放只还原「用户文本 + 助手文本 + 工具调用 chip」，引用与提案卡片不回放
  （审批中心仍是提案状态的权威视图）。
- 接口：`GET /api/conversations?limit=`（默认 50、上限 200）、
  `GET /api/conversations/{id}`（不存在 404）、`DELETE /api/conversations/{id}`。

## 审批护栏

| 规则 | 阈值 |
|---|---|
| 最低折扣 | 7 折（`new_price ≥ list_price × 0.7`） |
| 单次涨幅 | ≤ 20%（`new_price ≤ current_price × 1.2`） |
| 同 SKU 24h 改价 | ≤ 2 次 |
| 促销预算 | ≤ 5000 元 |

阈值常量在 `core/merchant_agent/guardrails.py`（`MIN_DISCOUNT_RATIO` / `MAX_INCREASE_RATIO` /
`MAX_DAILY_PRICE_CHANGES` / `MAX_PROMO_BUDGET`），文档与代码改一处即可对照。

### 安全边界

- **结构隔离，不是提示词约定**：`apply_change` / `reject_change` 刻意不出现在 `TOOLS` 里
  （见 `core/merchant_agent/tools.py` 的注册表），模型拿不到写生效的工具，
  说破嘴也只能 `stage_change` 暂存一条 pending 提案。
- **护栏是纯函数，审批时重算**：`check_guardrails(proposal, product, recent_price_changes_24h)`
  不读库、不读自然语言，只看提案、商品与近期次数。审批接口在**生效那一刻**才用
  「当时的商品状态」评估，而不是暂存时——暂存到审批之间商品可能已被改价，
  按旧状态放行等于让这条变更绕过护栏。有违规即 409 返回全部违规且不调用 `apply_change`（fail closed）。
- **每个决策都留痕**：`applied` / `rejected` / `guardrail_blocked` 三种动作全部写入 `audit_log`
  （操作人、时间、前后值或结构化违规清单）。被拦下也留痕：拦不住就不放行，但必须能回答
  「谁在什么时候试图让哪条违规提案生效」。
- **审批接口不鉴权，这是设计取舍**：本地演示形态（spec §1 的非目标），`approver` 只是请求体里
  自己声明的名字，不是经过认证的身份。因此 uvicorn 只绑 `127.0.0.1`，不要把端口直接暴露到公网。

## Eval

```bash
.venv/Scripts/python -m pytest tests/test_evals.py   # 脚本化替身，零 token
```

`evals/cases.yaml` 是照着**确定性种子数据**写的（如 `SKU-012` 现货 48 件），用例里的
`expect_facts` 断言的是模型最终正文中的关键事实（种子数字或关键措辞，如「审批」）——
改种子或改措辞就得同步改用例。

指标：`tool_accuracy` / `proposal_accuracy` / `fact_hit_rate` / `avg_steps`。
`expect_tools` 是子集判定（列出的工具都调到即可，多调不算错），`expect_facts` 是最终正文的子串匹配。
`pytest tests/test_evals.py` 用脚本化 LLM 校验指标执行器本身，是**零 token** 的自检。

### 跑真实模型

`python -m evals.runner` 会真的调模型、消耗 token，跑之前必须把变量**导出到当前 shell**：
它直接构造 `OpenAIChatClient()`（`core/merchant_agent/llm.py` 用 `os.getenv` 取值），而
`python -m evals.runner` **不是 uvicorn，没有 `--env-file` 这个开关，也不读 `.env` 文件**——
`.env` 只是上面那条 uvicorn 命令的原材料，对本命令无效。

```bash
# Git Bash（Windows）：把 .env 里的变量全导进当前 shell
set -a; source .env; set +a
.venv/Scripts/python -m evals.runner
# macOS / Linux：venv 路径改为 .venv/bin/python
```

```powershell
# PowerShell：逐个赋值，只在本终端会话内有效
$env:OPENAI_BASE_URL="https://api.deepseek.com"
$env:OPENAI_API_KEY="sk-..."
$env:MERCHANT_LLM_MODEL="deepseek-chat"
.venv\Scripts\python -m evals.runner
```

`MERCHANT_DB_PATH` 不必导：eval 每条用例都用 `:memory:` 库，不落盘。

## 目录结构

| 路径 | 职责 |
|---|---|
| `core/merchant_agent/` | 领域模型、Backend 协议、工具契约、Agent 循环、审批护栏、知识检索（BM25）、长期记忆 |
| `knowledge/` | 平台政策语料（RAG 检索源，按 `##` 分节，改文件即改知识） |
| `skills/` | 三个技能（Markdown，运行时注入提示词） |
| `adapters/sqlite/` | SQLite 实现与种子数据；`conversation_store.py` 负责会话落库 |
| `api/` | FastAPI 路由（对话 / 审批 / 只读经营视图 / 记忆管理 / 会话列表）与 `/health` |
| `frontend/` | 前端源码（Vue 3 + Vite + Element Plus + ECharts），`npm run build` 输出到 `web/` |
| `web/` | 前端构建产物（已提交；后端一条 uvicorn 命令即带完整四页前端） |
| `evals/` | 用例与指标执行器 |
| `tests/` | pytest 套件：单元、API、eval、Web 页与 README 契约（`:memory:` 库 + 脚本化 LLM） |
| `docs/` | 设计文档与实施计划 |
| `scripts/smoke.py` | 离线冒烟：脚本化 LLM 跑「提案 → 审批」闭环 |

### 安装形态

本项目按「**从仓库根目录跑源码**」交付：`pip install -e .` 这种可编辑安装即可，
`skills/`、`knowledge/` 与 `web/` 都是相对包路径解析的（`api/deps.py` 的 `SKILLS_DIR` /
`KNOWLEDGE_DIR`、`api/app.py` 的 `WEB_DIR`），并且**不在 wheel 的打包范围内**；同样不在包内的还有
`adapters/sqlite/schema.sql`。因此把 wheel 装到别处后启动，`create_app` 在装配阶段就会失败：
`api/app.py:37` 的 `default_backend()` 先读 `schema.sql`，缺文件直接抛 `FileNotFoundError`；
即便补上 schema，下一步构建系统提示词（`api/app.py:39` → `system_prompt()`）也会因 `skills/`
缺失抛 `FileNotFoundError("技能文件缺失 …")`；再往下 `api/app.py:41` 的 `default_knowledge()`
是启动必读资产，`knowledge/` 缺失同样直接抛 `FileNotFoundError("知识库目录缺失 …")`，
`api/app.py:63` 那个 `StaticFiles` 挂载根本走不到。
若 `schema.sql`、`skills/` 与 `knowledge/` 都在而 `web/` 缺失，才会轮到静态挂载报错、`/` 打不开。
结论不变：要部署成品包，需要把 `skills/`、`knowledge/`、`web/` 与
`adapters/sqlite/schema.sql` 一并纳入数据文件，并确认这几处路径解析。
