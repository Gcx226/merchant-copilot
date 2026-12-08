# merchant-copilot RAG 知识库设计

日期：2026-12-08
状态：已确认（方案 A：最小闭环）
上游：`2026-12-02-merchant-agent-design.md`（本期不改既有架构，只做增量）

## 1. 定位与范围

给现有 ReAct Agent 增加第 7 个**只读工具** `search_policy`：平台规则/政策类问题
（价格保护、退换货、大促报名、违规处罚、发票结算）先查本地知识库再回答，回答标注出处。

知识的价值要与现有审批流咬合：提案的 evidence 可以引用政策条款，但**政策不改变
审批护栏的硬阈值**——护栏仍是审批时唯一放行标准。

本期范围：

- `knowledge/` 语料（5 篇平台政策 Markdown）
- 纯 Python BM25 检索模块（零新依赖、确定性、离线可测）
- 工具注册表新增 `search_policy`，`dispatch_tool` / `Agent` / `create_app` 注入知识索引
- SSE 新增 `tool_result` 事件（带引用标题）+ 前端引用 chip
- 提示词规则 8 + eval 用例 + README

非目标（明确不做）：

- embedding / 向量检索（`KnowledgeIndex` 接口预留，未来可换实现）
- 知识库管理页面 / 文档上传（文档 = 文件，git 管理）
- 长期 Memory（下一轮独立立项，单独 spec）
- 修改 `/chat` 与 `/changes` 的既有事件与字段（只新增事件，不删不改）

## 2. 关键决策

| 决策 | 选择 | 理由 |
|---|---|---|
| 检索算法 | 本地 BM25（k1=1.5，b=0.75） | 零依赖、确定、离线可测；政策术语固定，词法召回够用 |
| 中文切分 | 连续 CJK 串切二字组 | 无分词词典依赖；"价格保护"→价格/格保/保护 |
| 接入形态 | 模型自主调用的工具 | 与 ReAct 架构同构，工具调用可观测，演示线完整 |
| 分块 | 按 `##` 章节切 | 政策条款天然按节独立，不需要滑动窗口 |
| 引用展示 | SSE `tool_result` 只带 doc/section 标题 | 控制帧体积；前端只需要 chip，不需要全文 |
| 注入路径 | `dispatch_tool(..., knowledge=None)` 可选参数 | 既有三参调用全兼容；知识缺失时工具结构化报错而非进程崩 |

## 3. 语料与目录

```
knowledge/
  price_protection.md   # 价格保护
  returns.md            # 退换货
  campaign.md           # 大促活动
  violations.md         # 违规处罚
  invoices.md           # 发票与结算
```

每篇格式：

```markdown
# 价格保护

## 保护期
自签收之日起 15 天内……

## 适用条件
……
```

- 加载时校验：目录必须存在；目录下无 `.md` 或所有文件无 `##` 章节 → 启动报错
  （与 `skills/` 同策略：不静默降级）。
- 文档要求原创内容，覆盖可检索的确定性事实（天数、次数、比例、条件），
  便于 eval 断言与演示复述。

## 4. 检索模块（`core/merchant_agent/knowledge.py`）

数据形状：

```python
@dataclass(frozen=True)
class Passage:
    doc: str        # 文档标题（# 行文本）
    section: str    # 章节标题（## 行文本）
    text: str       # 章节正文（不含标题行）
    score: float    # BM25 分数，保留 4 位小数
```

接口：

```python
class KnowledgeIndex:
    @classmethod
    def build(cls, dir: Path) -> "KnowledgeIndex": ...   # 启动时构建一次，之后只读
    def search(self, query: str, top_k: int = 3) -> list[Passage]: ...
```

构建：

1. 按文件名排序读入所有 `.md`（排序保证同分时结果稳定）。
2. 每篇按行扫描：`# ` 记 doc，`## ` 切新 chunk，正文累计到当前 chunk。
   文档级 `#` 之前的内容忽略；空 chunk（无正文）丢弃。
3. 分词（构建与查询共用同一函数）：
   - 连续 CJK 字符（`\u4e00-\u9fff`）→ 二字组；长度为 1 的串保留单字；
   - 连续 ASCII 字母/数字 → 小写整词；标点与空白为分隔符。
4. BM25：`idf = ln(1 + (N - df + 0.5) / (df + 0.5))`，
   `score = Σ idf * tf*(k1+1) / (tf + k1*(1 - b + b*len(d)/avgdl))`。

检索：

- 查询分词后对每个 term 累加；分数为 0 的 chunk 不返回；
- 按 score 降序、同分按构建顺序升序（稳定）；
- 截断到 `top_k`；`top_k` 越界由工具层 pydantic 拦截（1..5）。

## 5. 工具契约变更（`core/merchant_agent/tools.py`）

新增（第 7 个，读类）：

```python
class SearchPolicyArgs(BaseModel):
    query: str = Field(min_length=1, pattern=r"\S")
    top_k: int = Field(default=3, ge=1, le=5)
```

注册：

```python
ToolSpec("search_policy",
         "检索平台规则与政策知识库（价格保护、退换货、大促报名、违规处罚、发票）。"
         "涉及规则/政策的问题必须先查再答，并在回答中标注出处。",
         SearchPolicyArgs, _search_policy)
```

结果形状（成功）：

```json
{
  "passages": [
    {"doc": "价格保护", "section": "保护期", "text": "……(≤400 字)", "score": 8.1234}
  ],
  "query": "价格保护期多久"
}
```

- 单段正文超过 400 字时截断并追加 `…`；top_k 上限 5 已在参数层限制。
- 无命中：`{"passages": [], "query": ...}`，由提示词规则要求模型如实说"知识库没有相关规定"。

分发签名：

```python
def dispatch_tool(name: str, args: dict | str, backend: MerchantBackend,
                  knowledge: KnowledgeIndex | None = None) -> dict: ...
```

- `name == "search_policy"` 且 `knowledge is None` →
  `{"error": "tool_failed", "message": "知识库未初始化"}`（既有错误分类，不新增类别）。
- `search_policy` 的 handler 签名是 `(args, backend, knowledge)`，由 `dispatch_tool`
  对这一个工具走单独分支调用；其余 6 个工具 handler 保持 `(args, backend)` 不变，
  不引入统一 context 对象。
- 既有调用方式（3 个位置参数）全部兼容。

## 6. 注入路径

- `Agent.__init__(backend, llm, system_prompt, *, knowledge=None, max_steps=8)`：
  `knowledge` 为 keyword-only，避免破坏既有位置参数。
  `Agent._run_tool` 把 `self.knowledge` 传给 `dispatch_tool`。
- `api/deps.py` 新增：

```python
KNOWLEDGE_DIR = ROOT / "knowledge"
def default_knowledge() -> KnowledgeIndex: ...
```

- `create_app`：签名扩为 `create_app(backend=None, llm=None, *, prompt=None, knowledge=None)`，
  装配时 `app.state.knowledge = knowledge if knowledge is not None else default_knowledge()`；
  `api/chat.py` 构造 Agent 时传入 `knowledge=state.knowledge`。
- 测试注入：沿用现有显式注入模式（测试永远不读真实 `knowledge/` 目录时，
  用临时目录或内存索引构造 KnowledgeIndex）。

## 7. SSE 契约（只增不改）

新增事件（`search_policy` 成功执行后，紧跟其 `tool_call` 之后发出）：

```json
{"type": "tool_result", "name": "search_policy",
 "citations": [{"doc": "价格保护", "section": "保护期"}]}
```

- 无命中时 `citations: []` 照发，前端可据此显示"未命中"或忽略。
- 发送时机与 `change_proposal` 一致：工具结果已落历史之后、下一个模型调用之前。
- 既有事件（`session` / `text_delta` / `tool_call` / `change_proposal` /
  `error` / `turn_complete` / `[DONE]`）字段与顺序语义不变。

## 8. 提示词（`core/merchant_agent/prompt.py`）

硬性规则追加第 8 条：

> 8. 涉及平台规则/政策（价格保护、退换货、大促报名、违规处罚、发票）的问题，
> 必须先调用 search_policy 再回答；回答标注出处（文档·章节）。检索未命中就直说
> "知识库没有相关规定"，禁止编造。政策条款不改变审批护栏的硬阈值。

工具清单追加一行 `search_policy` 说明。提案规则（第 3/4 条）不变；evidence 引用
政策章节作为推荐做法写进 `pricing_promo.md` 技能文件（一行即可，不新增技能）。

## 9. 前端（`frontend/src/views/Chat.vue`）

- 消息对象新增 `citations: []`；`streamChat` 收到 `tool_result` 时
  `assistant.citations.push(...event.citations)`。
- 气泡底部（工具 chip 之后）渲染"知识引用"行：每个 chip 显示 `文档·章节`，
  样式复用 chip 体系（换色系，非破坏性新增 class）。
- 不展开全文、不跳转；其余页面与组件零改动。
- 构建产物重新输出到 `web/`（保持"一条 uvicorn 命令"承诺）。

## 10. 错误处理汇总

| 场景 | 行为 |
|---|---|
| `knowledge/` 缺失 / 无 md / 全部无章节 | 启动即抛错，不出残缺能力 |
| query 空白、top_k 越界 | pydantic → `invalid_argument`（沿用统一出口） |
| 未注入 knowledge | 工具返回 `tool_failed: 知识库未初始化`，不打断整轮 |
| 检索内部异常 | `dispatch_tool` 兜底 `tool_failed`，回灌模型 |
| 无命中 | 空 passages，模型按规则如实说明 |
| 上下文体积 | 单段 ≤400 字、top_k ≤5、默认 3 |

## 11. 测试策略（全部离线、零 token）

| 层级 | 文件 | 覆盖 |
|---|---|---|
| 检索单元 | `tests/test_knowledge.py`（新） | 分块元数据；中文二字组/ASCII/数字分词；已知查询命中预期章节；同分稳定；空目录/无章节报错；top_k 截断；400 字截断在工具层 |
| 工具契约 | `tests/test_tools.py`（补） | search_policy 参数校验；未注入知识库的报错；结果 shape 与分数类型 |
| Agent 事件 | Agent 剧本测试（补） | 模型调 search_policy → 结果回灌 → 最终回答；`tool_result` 帧在 `tool_call` 之后 |
| SSE 契约 | `tests/test_api_chat.py`（补） | 流中出现 `tool_result` 帧；既有帧不变 |
| Web 契约 | `tests/test_web.py`（补） | bundle 含 `search_policy` |
| Eval | `evals/cases.yaml`（补 2 条） | 政策问答：expect_tools 含 search_policy，expect_facts 命中政策术语；无命中如实说明（人工浏览器验收，见 §12.1） |
| README | `tests/test_readme.py`（补） | "知识库"章节存在、`knowledge/` 目录行存在 |

## 12. 验收口径

1. `pytest` 全绿（含新增用例）。
2. 真实模型浏览器三条演示问法全部达标：
   - "价格保护期几天" → 工具 chip → 回答带 `文档·章节` 出处 → 引用 chip 出现；
   - "报名大促有什么条件" → 先 `search_policy` 再给条件清单；
   - "退货超过 100 次怎么处理"（知识库无此内容；人工实际验证问法为"海外仓关税"，退货类问题会弱命中"退货率异常"，不适合作无命中样例）→ 如实说没有相关规定，不编造。
3. 新增一篇 md 到 `knowledge/` 后重启即可检索，无需改代码。
4. 既有演示路径不回归：提案 → 审批 → 护栏拦截链路与三个页面照常。

### 12.1 「无命中如实说明」只做人工验收

"无命中如实说明"是人工浏览器验收项，已随真实模型 E2E 验证：问海外仓关税，助手回答
"知识库中没有…的相关规定"，并拒绝对税率编造数字。不把它写成自动化 eval 断言——词法 BM25
对任意查询几乎总有弱命中，"无命中"断言不可靠；eval 层的政策用例因此只断言 expect_facts
里的政策术语与措辞，不对 passages 是否为空做判定。

## 13. 风险与缓解

- **词法召回的同义词问题**：政策文档术语固定、查询多为原词，影响可控；
  接口已按 `search(query, top_k)` 收口，未来换向量实现不动调用方。
- **引用 chip 增加帧类型**：只增不改，旧前端忽略未知事件不受影响；
  `/chat` 契约测试兜底。
- **eval 事实词与语料耦合**：政策文档改动需同步 expect_facts，与现有
  seed 数字同等级别的维护成本，README 中注明。
