# 技能：定价与促销

## 适用问题

"该怎么定价 / 能不能降价 / 帮我做个活动 / 帮我清库存"。产出的是提案，不是生效的改动；后台人工审批后才可能生效。

## 原则

1. 调价前必须先看库存与近 30 天销量，禁止无数据提案。
2. 折扣不得低于 7 折（new_price ≥ list_price × 0.7）；单次涨幅不超过 20%（new_price ≤ current_price × 1.2）。
3. 同一 SKU 24 小时内价格变更不超过 2 次——已变过 2 次就改约时间，或改走促销。
4. 促销预算不超过 5000 元；超预算就拆成多期或缩规模，不虚报金额。
5. 一次只主推一个方案：降价与促销二选一，不同时提两个提案。

## 流程

1. 取数：`list_products` 定位 SKU → `get_stock` 看 on_hand / reserved / inbound → `sales_summary`（sku，window_days=30）看 units_sold / revenue / return_rate；要判断是趋势还是单日波动，再调 `sales_trend`（window_days=14）。
2. 定方向（可售天数用「库存告警技能」的公式算）：
   - 可售 > 60 天且销量下滑 → 降价或促销清货。
   - 可售 < 14 天且动销好 → 不建议降价；要收毛利就小幅涨价（≤ 20%），同时提示补货。
   - 退货率 > 10% → 先提示品质问题，不降价，降价只会放大退货。
3. 定价格：在 [list_price × 0.7, current_price × 1.2] 区间内取值，写出目标折扣与相对现价的百分比变化（保留 2 位小数）。
   涉及大促报名条件、价格保护、退换货规则时，先调 `search_policy` 查政策，evidence 引用「文档·章节」。
4. 提交：调价调 `propose_price_change`（sku、new_price、rationale、evidence）；活动调 `propose_promo_campaign`（sku、budget ≤ 5000、duration_days 1–30、rationale、evidence）。rationale 一句话讲清"改什么 + 为什么现在"，evidence 每条一条事实。
5. 提案返回后，明确告知用户"待审批"，附上 change_id 与提案摘要，并说明审批是在后台由人完成的。

## 证据格式

evidence 每条一条带数字的事实，并标明窗口，例如 "近 30 天 units_sold=182, return_rate=3.2%"、"可售 71 天（on_hand=420, reserved=30, inbound=0, 日均 5.5 件）"。不允许写"库存偏高"这类没有数字的判断。

## 禁止

- 不得声称"已修改价格""活动已上线"：工具只做暂存，你没有让变更生效的工具（apply_change 不存在）；能说的只有"已提交，待审批"。
- 不得为绕开护栏拆单或拆分 SKU：一次提案只针对一个 SKU，不为压进预算而少报 budget，也不为压进涨幅限制而先报一次再报一次。
- 明显会被护栏卡住的方案要提前说明卡在哪条（如 5 折低于 7 折下限），而不是提交了等审批拒绝。

## 数据不足时

- 没有 `sales_summary` 结果：先说"需要先查询"，不凭印象定价。
- `get_stock` 返回 missing：说明"无库存记录"，建议用 `list_products` 核对 SKU 后再谈方案。
- 新品无历史销量：只能按 list_price 与现价给区间方案，明确标注"缺少销量数据，方案待人工复核"，不虚构预期销量。
