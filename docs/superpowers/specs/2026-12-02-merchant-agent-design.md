# merchant-copilot 设计文档

日期：2026-12-02
状态：待评审
参考实现：anthropics/commerce-agents（merchant-agent 部分）

## 1. 定位与非目标

merchant-copilot 是面向电商运营人员的后台 Agent：

- 能查经营数据（销量、趋势、库存）
- 能发现库存风险并给出建议
- 能拟定调价与促销方案
- 任何改动商品 / 价格 / 库存的动作，都必须人工在后台点确认才生效

**非目标（本期不做）：**

- 支付、真实下单、真实发货
- 跨会话用户偏好记忆
- 多 Agent 拆分（不做意图路由器 + 子 Agent）
- 长任务调度、定时任务、消息推送
- 多租户与权限体系（单商家单账户）

## 2. 关键决策

| 决策 | 选择 | 理由 |
|---|---|---|
| Agent 内核 | 自研 ReAct 循环（约 150 行） | 代码量小于引入 LangGraph，且审批中断点需要完全自控；面试可逐行解释 |
| 模型接入 | OpenAI 兼容协议（DeepSeek / 通义千问 / Ollama） | 国内直连、成本低；`LLMClient` 协议预留多模型扩展位 |
| 能力扩展方式 | Markdown 技能文件注入 system prompt | 对齐参考实现；改行为不改 Python |
| 写操作模型 | staged change + 人工审批 | 模型在结构上无法直接落库 |
| 存储 | SQLite（stdlib） | 零部署成本，schema 可平移到 Postgres |
| 前端 | 单页 HTML + 原生 fetch/EventSource，无构建步骤 | 省掉 npm 工具链，时间留给 eval |

## 3. 目录结构

```
merchant-copilot/
├── core/merchant_agent/
│   ├── __init__.py
│   ├── types.py        # Pydantic 模型
│   ├── backend.py      # MerchantBackend 协议（只读4组 + 写2个）
│   ├── llm.py          # LLMClient 协议 + OpenAIChatClient
│   ├── tools.py        # 工具契约表：JSON Schema + Pydantic 校验 + backend 绑定
│   ├── prompt.py       # 系统提示词（安全约束 + 技能全文注入）
│   └── agent.py        # 手写循环：stream_turn()
├── skills/
│   ├── analytics.md
│   ├── inventory_alert.md
│   └── pricing_promo.md
├── adapters/sqlite/
│   ├── schema.sql
│   ├── seed.py         # 30 个 SKU + 库存 + 近 30 天销量
│   └── backend.py
├── api/
│   ├── app.py
│   ├── chat.py         # POST /chat（SSE）
│   └── changes.py      # GET /changes、POST /changes/{id}/approve|reject
├── web/
│   └── index.html      # 对话区 + 待审批列表
├── evals/
│   ├── cases.yaml
│   └── runner.py
├── tests/
├── .env.example
├── pyproject.toml
└── README.md
```

## 4. 数据模型（types.py）

```python
class Product: sku, title, category, list_price, currency, status
class StockItem: sku, on_hand, reserved, inbound, lead_time_days, updated_at
class SalesSummary: sku, window_days, units_sold, revenue, return_rate
class SalesTrend: sku, points: list[TrendPoint]  # TrendPoint = date, units, revenue
class ChangeProposal: kind: Literal["price","promo"], sku, payload: dict, rationale: str, evidence: list[str]
class StagedChange: id, proposal, status: Literal["pending","approved","rejected","applied"], created_at, decided_at, decided_by, reject_reason
class AppliedChange: id, applied_at, before: dict, after: dict
```

约束：`ChangeProposal.rationale` 必填且非空，`evidence` 必须引用工具返回的数据（用于 eval 检查幻觉）。

## 5. Backend 契约（backend.py）

**只读（可暴露给模型）：**

| 方法 | 签名 |
|---|---|
| list_products | `(query: str, limit: int) -> list[Product]` |
| get_stock | `(skus: list[str]) -> list[StockItem]` |
| sales_summary | `(sku: str, window_days: int) -> SalesSummary` |
| sales_trend | `(sku: str, window_days: int) -> SalesTrend` |

**写（不进工具注册表）：**

| 方法 | 签名 | 调用方 |
|---|---|---|
| stage_change | `(proposal: ChangeProposal) -> StagedChange` | 工具层 |
| apply_change | `(change_id: str, approver: str) -> AppliedChange` | 仅审批 API |

**硬隔离要求：**`apply_change` 不出现在工具注册表中，模型无调用途径。测试用例必须断言这一点：遍历注册表，断言不存在任何可写生效的方法。

## 6. 工具契约（tools.py，模型可见 6 个）

只读 4 个：`list_products`、`get_stock`、`sales_summary`、`sales_trend`
写 2 个：`propose_price_change`、`propose_promo_campaign`

每个工具定义：name、description、JSON Schema 参数、Pydantic 校验模型、backend 绑定。

两个写工具的返回值：

```json
{ "change_id": "...", "status": "pending", "summary": "SKU-012 由 129 元降至 99 元（-23%），理由：库存 62 天，近 30 天销量环比 -41%" }
```

并在 tool_result 中附一句固定提示：该变更待人工审批，未生效。

校验失败时返回结构化错误而非抛异常：

```json
{ "error": "invalid_argument", "field": "new_price", "message": "new_price 必须为正数且不高于 list_price" }
```

## 7. Agent 循环（agent.py）

```
stream_turn(session_messages, user_input):
  messages = [system] + history + [user]
  for step in range(MAX_STEPS=8):
      resp = llm.chat(messages, tools=TOOL_SCHEMAS, stream=True)
      yield text_delta...
      if not resp.tool_calls:
          return  # end_turn
      for call in resp.tool_calls:
          validate -> execute -> yield tool_call
          messages.append(tool_result)
  yield turn_complete(reason="max_steps")
```

- 每轮最多 8 步，超限强制收尾并说明
- 单工具执行异常不回滚整轮，作为 tool_result 回灌让模型自行处理
- `LLMClient` 协议：`chat(messages, tools, stream) -> AsyncIterator[Chunk]`，实现 `OpenAIChatClient`（base_url/key/model 走环境变量）

## 8. 数据流

**对话轮**

```
浏览器 -> POST /chat {session_id, message}
       -> agent.stream_turn()
       -> SSE: text_delta | tool_call | change_proposal | turn_complete
       -> 会话历史存进程内 dict[session_id]（本期不做持久化）
```

**审批**

```
GET  /changes?status=pending            -> 待审批列表（含 before/after diff）
POST /changes/{id}/approve {approver}   -> 护栏校验 -> apply_change -> 写 audit_log
POST /changes/{id}/reject  {approver, reason} -> 置 rejected，记录原因
```

**技能注入**

三个技能全文注入 system prompt（合计 < 3000 tokens）。保留 Markdown 格式，便于后续改为渐进式披露（index + read_skill 工具）。

## 9. 审批护栏（代码内硬编码，不交给模型）

apply 之前依次校验，任一失败即拒绝：

1. 折扣不低于 7 折（`new_price >= list_price * 0.7`）
2. 单 SKU 单次涨幅 ≤ 20%
3. 同 SKU 24 小时内价格变更次数 ≤ 2
4. 活动预算 ≤ 5000 元

返回结构化拒绝：

```json
{ "rejected": true, "rule": "max_daily_price_changes", "message": "SKU-012 24 小时内已变更 2 次", "limit": 2, "actual": 2 }
```

拒绝需写入 audit_log，不静默失败。

## 10. 错误处理

| 场景 | 处理 |
|---|---|
| 工具参数非法 | 结构化错误回灌，模型最多自我修正 2 次 |
| 工具不存在 | 同上，提示可用工具列表 |
| 循环超限 | 收尾并说明"已达最大步数" |
| LLM 超时 / 429 | 指数退避 3 次，仍失败则 SSE 推 error 事件，会话保留 |
| 重复 approve | 幂等：返回 `already_decided`，不重复落库 |
| SQLite 并发写 | WAL 模式 + 单连接写锁 |

## 11. 测试策略

| 层 | 内容 | token 成本 |
|---|---|---|
| 单测 | 工具参数校验、状态机 pending→approved/rejected/applied、4 条护栏、幂等、注册表无写生效方法 | 0 |
| 集成 | FakeLLM 按脚本返回 tool_calls，跑完整 loop 与审批闭环 | 0 |
| Eval | 真模型跑 cases.yaml（20-30 条） | 少量 |
| 手工验收 | 浏览器 golden path | 0 |

**Eval 指标定义**

- 工具选择准确率：期望工具集合与实际调用集合的完全匹配率
- 变更提案正确率：产出的 ChangeProposal 关键字段（kind/sku/方向）与期望一致的比例
- 事实命中率：最终答复中必含的关键数字（如"库存可售 62 天"）出现率
- 平均轮数：单 case 平均 LLM 调用次数

**Golden path（验收必须通过）**

1. 问"哪些 SKU 库存风险最高" → 返回带数据的清单
2. 追问某个 SKU → 给出销量趋势与建议
3. 说"给 SKU-012 做个降价方案" → 产出 pending change
4. 后台审批页看到 diff → 点通过
5. 重新查询 → 价格已变更，audit_log 有记录
6. 构造违规降价（5 折）→ 被护栏拒绝并显示原因

## 12. 里程碑（4 周）

| 周 | 交付 |
|---|---|
| W1 | 项目骨架、SQLite schema + seed、`get_stock` 单工具打通 CLI 循环 |
| W2 | 三个技能 + 6 个工具 + staged change + 护栏 + 单测 |
| W3 | FastAPI + SSE + 审批页 + 集成测试（FakeLLM） |
| W4 | eval 套件、调优、README（架构图 + 决策记录 + 指标表） |

## 13. 风险与缓解

| 风险 | 缓解 |
|---|---|
| 国产模型 tool_call 格式不稳 | `tools.py` 做一次宽松解析（兼容 `function.arguments` 为字符串的常见形态），并加 fake 用例覆盖 |
| 模型编造数据 | `evidence` 必填 + eval 事实命中率指标 |
| 演示时 LLM 不稳定 | 录制好的 FakeLLM 回放模式，作为降级演示路径 |
| 时间不足 | 优先保 W1-W3；eval 可降级为 10 条 |
