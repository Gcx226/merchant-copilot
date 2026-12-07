<script setup>
import { Refresh } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { onActivated, onBeforeUnmount, onDeactivated, reactive, ref } from 'vue'

import { approveChange, listChanges, rejectChange } from '@/api'
import { changeSummary, fmtTime, kindLabel, statusMeta } from '@/format'

const filter = ref('pending')
const rows = ref([])
const loading = ref(false)
const approver = ref(localStorage.getItem('copilot-approver') || 'ops@acme')

const dlg = reactive({
  visible: false, mode: 'approve', row: null, submitting: false, violations: [], reason: '',
})

async function load() {
  loading.value = true
  try {
    const data = await listChanges(filter.value === 'all' ? undefined : filter.value)
    rows.value = data.changes
  } catch (e) {
    ElMessage.error(e.message)
  } finally {
    loading.value = false
  }
}

function openDialog(row, mode) {
  dlg.visible = true
  dlg.mode = mode
  dlg.row = row
  dlg.violations = []
  dlg.reason = ''
}

async function submit() {
  const who = approver.value.trim()
  if (!who) {
    ElMessage.warning('请填写审批人')
    return
  }
  localStorage.setItem('copilot-approver', who)
  dlg.submitting = true
  try {
    if (dlg.mode === 'approve') {
      const data = await approveChange(dlg.row.id, who)
      if (data.result === 'already_decided') {
        ElMessage.info(`该变更已处理：${statusMeta(data.status).label}`)
      } else {
        ElMessage.success('已通过：变更已生效并写入审计')
      }
      dlg.visible = false
    } else {
      if (!dlg.reason.trim()) {
        ElMessage.warning('驳回必须填写原因')
        return
      }
      const data = await rejectChange(dlg.row.id, who, dlg.reason.trim())
      if (data.result === 'already_decided') {
        ElMessage.info(`该变更已处理：${statusMeta(data.status).label}`)
      } else {
        ElMessage.success('已驳回，商品价格未改动')
      }
      dlg.visible = false
    }
    load()
  } catch (e) {
    if (e.status === 409 && e.data && e.data.violations) {
      // 护栏拦截：提案保持待审批，把全部违规一次性展示
      dlg.violations = e.data.violations
      ElMessage.warning('护栏拦截：该提案不能生效')
    } else {
      ElMessage.error(e.message)
    }
  } finally {
    dlg.submitting = false
  }
}

let timer = null
function startTimer() {
  stopTimer()
  timer = setInterval(() => {
    if (!document.hidden) load()
  }, 20000)
}
function stopTimer() {
  if (timer) {
    clearInterval(timer)
    timer = null
  }
}
// keep-alive 下组件只挂载一次：首次进入与每次切回都由 onActivated 负责加载与恢复轮询
onActivated(() => {
  load()
  startTimer()
})
onDeactivated(stopTimer)
onBeforeUnmount(stopTimer)
</script>

<template>
  <div>
    <div class="filter-bar">
      <el-radio-group v-model="filter" @change="load">
        <el-radio-button value="pending">待审批</el-radio-button>
        <el-radio-button value="applied">已通过</el-radio-button>
        <el-radio-button value="rejected">已驳回</el-radio-button>
        <el-radio-button value="all">全部</el-radio-button>
      </el-radio-group>
      <el-button :icon="Refresh" @click="load">刷新</el-button>
    </div>

    <el-card shadow="never">
      <el-table v-loading="loading" :data="rows" size="default" row-key="id">
        <el-table-column type="expand">
          <template #default="{ row }">
            <div style="padding: 4px 24px 14px 56px">
              <div class="detail-label">理由</div>
              <div class="detail-block">{{ row.rationale }}</div>
              <div class="detail-label">数据证据</div>
              <ul class="proposal-evidence" style="margin: 0">
                <li v-for="(item, i) in row.evidence" :key="i">{{ item }}</li>
              </ul>
              <div class="detail-label">提案参数</div>
              <div class="detail-block mono">{{ JSON.stringify(row.payload) }}</div>
              <template v-if="row.decided_at">
                <div class="detail-label">决策信息</div>
                <div class="detail-block">
                  {{ fmtTime(row.decided_at) }} · {{ row.decided_by || '—' }}
                  <span v-if="row.reject_reason"> · 原因：{{ row.reject_reason }}</span>
                </div>
              </template>
            </div>
          </template>
        </el-table-column>
        <el-table-column prop="id" label="编号" width="130">
          <template #default="{ row }"><span class="mono">{{ row.id }}</span></template>
        </el-table-column>
        <el-table-column label="类型" width="80">
          <template #default="{ row }">
            <el-tag size="small" effect="plain" :type="row.kind === 'price' ? 'primary' : 'success'">
              {{ kindLabel(row.kind) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="sku" label="SKU" width="100" />
        <el-table-column label="提案内容" min-width="220">
          <template #default="{ row }">
            <div>{{ changeSummary(row) }}</div>
            <div style="font-size: 12px; color: #93a1b5; margin-top: 2px" :title="row.rationale">
              {{ row.rationale }}
            </div>
          </template>
        </el-table-column>
        <el-table-column label="提交时间" width="110">
          <template #default="{ row }"><span class="mono">{{ fmtTime(row.created_at) }}</span></template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="statusMeta(row.status).tag" effect="light">
              {{ statusMeta(row.status).label }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="150" fixed="right">
          <template #default="{ row }">
            <template v-if="row.status === 'pending'">
              <el-button type="primary" size="small" @click="openDialog(row, 'approve')">通过</el-button>
              <el-button type="danger" size="small" plain @click="openDialog(row, 'reject')">驳回</el-button>
            </template>
            <span v-else style="font-size: 12px; color: #9aa8bc">
              {{ row.decided_by || '已处理' }}
            </span>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-dialog
      v-model="dlg.visible"
      :title="dlg.mode === 'approve' ? '通过提案' : '驳回提案'"
      width="520px"
      destroy-on-close
    >
      <template v-if="dlg.row">
        <el-descriptions :column="1" size="small" border>
          <el-descriptions-item label="提案">
            {{ changeSummary(dlg.row) }}
          </el-descriptions-item>
          <el-descriptions-item label="理由">{{ dlg.row.rationale }}</el-descriptions-item>
        </el-descriptions>

        <el-alert
          v-if="dlg.mode === 'approve'"
          style="margin-top: 14px"
          type="info"
          :closable="false"
          show-icon
          title="审批时护栏会按当前商品状态重新校验；违规提案不会生效。"
        />
        <el-alert
          v-if="dlg.violations.length"
          style="margin-top: 14px"
          type="error"
          :closable="false"
          show-icon
          title="护栏拦截，提案仍保持待审批："
        >
          <div
            v-for="(v, i) in dlg.violations"
            :key="i"
            class="violation-item"
          >
            {{ v.message }}（规则 {{ v.rule }}）
          </div>
        </el-alert>

        <el-form label-width="72px" style="margin-top: 16px">
          <el-form-item label="审批人">
            <el-input v-model="approver" placeholder="例如 ops@acme" />
          </el-form-item>
          <el-form-item v-if="dlg.mode === 'reject'" label="驳回原因">
            <el-input v-model="dlg.reason" type="textarea" :rows="3" placeholder="驳回原因会写入审计" />
          </el-form-item>
        </el-form>
      </template>

      <template #footer>
        <el-button @click="dlg.visible = false">取消</el-button>
        <el-button
          :type="dlg.mode === 'approve' ? 'primary' : 'danger'"
          :loading="dlg.submitting"
          @click="submit"
        >
          {{ dlg.mode === 'approve' ? '确认通过' : '确认驳回' }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>
