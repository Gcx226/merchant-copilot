<script setup>
import { Search } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import * as echarts from 'echarts'
import { computed, nextTick, onActivated, onBeforeUnmount, onMounted, reactive, ref } from 'vue'

import { getOverview, getProducts, getTrend } from '@/api'
import { money, percent, signedPercent } from '@/format'

const loading = ref(true)
const kpis = ref(null)
const risk = ref([])
const high = ref([])
const trend = ref(null)

const kpiCards = computed(() => {
  const k = kpis.value || {}
  return [
    {
      label: '在售 SKU', value: k.sku_count ?? '—', sub: '全部商品',
      icon: 'Goods', bg: 'rgba(47,111,237,.12)', color: '#2f6fed',
    },
    {
      label: '近 30 天销量', value: `${(k.units_30d ?? 0).toLocaleString()} 件`,
      sub: `数据截至 ${k.latest_date || '—'}`, icon: 'TrendCharts',
      bg: 'rgba(20,184,166,.14)', color: '#0d9488',
    },
    {
      label: '近 30 天营收', value: money(k.revenue_30d ?? 0),
      sub: '口径：商品销售额', icon: 'Wallet',
      bg: 'rgba(124,58,237,.12)', color: '#7c3aed',
    },
    {
      label: '近 30 天退货率', value: percent(k.return_rate_30d ?? 0),
      sub: '退货件数 / 销量', icon: 'Warning',
      bg: 'rgba(234,88,12,.12)', color: '#ea580c',
    },
  ]
})

const products = reactive({ items: [], total: 0, page: 1, size: 10, q: '', loading: false })

const chartEl = ref(null)
let chart = null

function renderChart() {
  if (!chartEl.value || !trend.value) return
  chart = chart || echarts.init(chartEl.value)
  const points = trend.value.points || []
  chart.setOption({
    grid: { left: 52, right: 62, top: 40, bottom: 30 },
    tooltip: { trigger: 'axis' },
    legend: { top: 4, right: 8, itemWidth: 14, textStyle: { color: '#6b7a90', fontSize: 12 } },
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: points.map((p) => p.date.slice(5)),
      axisLine: { lineStyle: { color: '#d7dde6' } },
      axisLabel: { color: '#8794a6', fontSize: 11 },
    },
    yAxis: [
      {
        type: 'value', name: '件', nameTextStyle: { color: '#8794a6' },
        splitLine: { lineStyle: { color: '#eef1f5' } },
        axisLabel: { color: '#8794a6', fontSize: 11 },
      },
      {
        type: 'value', name: '元', nameTextStyle: { color: '#8794a6' },
        splitLine: { show: false },
        axisLabel: {
          color: '#8794a6', fontSize: 11,
          formatter: (v) => (v >= 10000 ? `${Math.round(v / 10000)}万` : v),
        },
      },
    ],
    series: [
      {
        name: '销量（件）',
        type: 'line',
        smooth: true,
        symbol: 'none',
        data: points.map((p) => p.units),
        lineStyle: { width: 2.5, color: '#2f6fed' },
        itemStyle: { color: '#2f6fed' },
        areaStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: 'rgba(47,111,237,.22)' },
            { offset: 1, color: 'rgba(47,111,237,0)' },
          ]),
        },
      },
      {
        name: '营收（元）',
        type: 'bar',
        yAxisIndex: 1,
        barWidth: 7,
        data: points.map((p) => p.revenue),
        itemStyle: { color: 'rgba(20,184,166,.45)', borderRadius: [4, 4, 0, 0] },
      },
    ],
  })
}

function onResize() {
  if (chart) chart.resize()
}

async function loadProducts() {
  products.loading = true
  try {
    const data = await getProducts({
      q: products.q.trim(), limit: products.size, offset: (products.page - 1) * products.size,
    })
    products.items = data.items
    products.total = data.total
  } catch (e) {
    ElMessage.error(e.message)
  } finally {
    products.loading = false
  }
}

function searchProducts() {
  products.page = 1
  loadProducts()
}

function rowClass({ row }) {
  return row.risk_type === 'stockout' ? 'row-danger' : 'row-warning'
}

onMounted(async () => {
  try {
    const [overview, trendData] = await Promise.all([getOverview(), getTrend(30)])
    kpis.value = overview.kpis
    risk.value = overview.risk_skus
    high.value = overview.high_return
    trend.value = trendData
    await nextTick()
    renderChart()
  } catch (e) {
    ElMessage.error(e.message)
  } finally {
    loading.value = false
  }
  loadProducts()
  window.addEventListener('resize', onResize)
})

// keep-alive 切回时容器此前被隐藏，尺寸可能变化，重新量一次
onActivated(async () => {
  await nextTick()
  onResize()
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', onResize)
  if (chart) {
    chart.dispose()
    chart = null
  }
})
</script>

<template>
  <div v-loading="loading">
    <div class="kpi-grid">
      <el-card v-for="card in kpiCards" :key="card.label" class="kpi-card" shadow="never">
        <div class="kpi-icon" :style="{ background: card.bg, color: card.color }">
          <el-icon><component :is="card.icon" /></el-icon>
        </div>
        <div>
          <div class="kpi-label">{{ card.label }}</div>
          <div class="kpi-value">{{ card.value }}</div>
          <div class="kpi-sub">{{ card.sub }}</div>
        </div>
      </el-card>
    </div>

    <el-row :gutter="16">
      <el-col :xs="24" :lg="16">
        <el-card shadow="never">
          <div class="card-title">
            <span>全店销量与营收趋势</span>
            <span class="hint">近 30 天 · 数据截至 {{ kpis?.latest_date || '—' }}</span>
          </div>
          <div ref="chartEl" class="chart-box"></div>
        </el-card>
      </el-col>
      <el-col :xs="24" :lg="8">
        <el-card shadow="never" style="height: 100%">
          <div class="card-title">
            <span>高退货率 SKU</span>
            <span class="hint">退货率 &gt; 10%</span>
          </div>
          <el-empty v-if="!high.length" description="暂无高退货 SKU" :image-size="70" />
          <div
            v-for="item in high"
            :key="item.sku"
            style="display: flex; align-items: center; justify-content: space-between; padding: 10px 0; border-bottom: 1px dashed #eef1f6"
          >
            <div>
              <div style="font-size: 13.5px; font-weight: 600">{{ item.title }}</div>
              <div style="font-size: 12px; color: #93a1b5">
                {{ item.sku }} · 30 天 {{ item.units_30d }} 件
              </div>
            </div>
            <el-tag type="danger" effect="light">{{ percent(item.return_rate) }}</el-tag>
          </div>
        </el-card>
      </el-col>
    </el-row>

    <el-card shadow="never" style="margin-top: 16px">
      <div class="card-title">
        <span>库存风险</span>
        <span class="hint">
          可售天数 =（现货 − 锁定 + 在途）÷ 近 7 天日均；低于 14 天为断货风险，高于 60 天为滞销
        </span>
      </div>
      <el-table :data="risk" :row-class-name="rowClass" size="default">
        <el-table-column label="风险" width="110">
          <template #default="{ row }">
            <el-tag :type="row.risk_type === 'stockout' ? 'danger' : 'warning'" effect="light">
              {{ row.risk_type === 'stockout' ? '断货风险' : '滞销' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="sku" label="SKU" width="100" />
        <el-table-column prop="title" label="商品" min-width="180" show-overflow-tooltip />
        <el-table-column label="可售天数" width="110" align="right">
          <template #default="{ row }">
            <b class="mono">{{ row.days_of_supply }}</b>
          </template>
        </el-table-column>
        <el-table-column label="现货 / 锁定 / 在途" width="150" align="center">
          <template #default="{ row }">
            <span class="mono">{{ row.on_hand }} / {{ row.reserved }} / {{ row.inbound }}</span>
          </template>
        </el-table-column>
        <el-table-column label="近 7 天日均" width="120" align="right">
          <template #default="{ row }">
            <span class="mono">{{ row.avg_daily_7d }}</span>
          </template>
        </el-table-column>
        <el-table-column label="7 天环比" width="110" align="right">
          <template #default="{ row }">
            <span
              class="mono"
              :style="{ color: (row.change_7d_pct || 0) < 0 ? '#e05252' : '#16a34a' }"
            >
              {{ row.change_7d_pct == null ? '—' : signedPercent(row.change_7d_pct) }}
            </span>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card shadow="never" style="margin-top: 16px">
      <div class="card-title">
        <span>商品明细</span>
        <div style="display: flex; gap: 8px">
          <el-input
            v-model="products.q"
            placeholder="搜索 SKU 或商品名"
            clearable
            style="width: 240px"
            @keyup.enter="searchProducts"
            @clear="searchProducts"
          />
          <el-button :icon="Search" @click="searchProducts">搜索</el-button>
        </div>
      </div>
      <el-table v-loading="products.loading" :data="products.items" size="default">
        <el-table-column prop="sku" label="SKU" width="100" />
        <el-table-column prop="title" label="商品" min-width="180" show-overflow-tooltip />
        <el-table-column prop="category" label="品类" width="120" />
        <el-table-column label="现价 / 标价" width="170" align="right">
          <template #default="{ row }">
            <span class="mono">{{ money(row.current_price) }}</span>
            <span style="color: #b6c0cf; font-size: 12px"> / {{ money(row.list_price) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="现货" width="80" align="right">
          <template #default="{ row }"><span class="mono">{{ row.on_hand }}</span></template>
        </el-table-column>
        <el-table-column label="可售天数" width="100" align="right">
          <template #default="{ row }">
            <span class="mono">{{ row.days_of_supply ?? '—' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="30 天销量" width="110" align="right">
          <template #default="{ row }"><span class="mono">{{ row.units_30d }}</span></template>
        </el-table-column>
        <el-table-column label="退货率" width="100" align="right">
          <template #default="{ row }">
            <span class="mono" :style="{ color: row.return_rate > 0.1 ? '#e05252' : '#475569' }">
              {{ percent(row.return_rate) }}
            </span>
          </template>
        </el-table-column>
      </el-table>
      <div style="display: flex; justify-content: flex-end; margin-top: 12px">
        <el-pagination
          v-model:current-page="products.page"
          layout="total, prev, pager, next"
          :total="products.total"
          :page-size="products.size"
          @current-change="loadProducts"
        />
      </div>
    </el-card>
  </div>
</template>
