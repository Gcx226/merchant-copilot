<script setup>
import { computed } from 'vue'

import { changeSummary, fmtTime, kindLabel, statusMeta } from '@/format'

const props = defineProps({
  change: { type: Object, required: true },
  status: { type: String, default: '' },
})

const meta = computed(() => statusMeta(props.status || props.change.status))
const summary = computed(() => props.change.summary || changeSummary(props.change))
</script>

<template>
  <div class="proposal">
    <div class="proposal-head">
      <el-tag size="small" effect="dark" :type="change.kind === 'price' ? 'primary' : 'success'">
        {{ kindLabel(change.kind) }}提案
      </el-tag>
      <b>{{ change.sku }}</b>
      <el-tag size="small" :type="meta.tag" effect="light">{{ meta.label }}</el-tag>
    </div>
    <div class="proposal-summary">{{ summary }}</div>
    <div class="proposal-why" v-if="change.rationale">理由：{{ change.rationale }}</div>
    <ul class="proposal-evidence" v-if="(change.evidence || []).length">
      <li v-for="(item, i) in change.evidence" :key="i">{{ item }}</li>
    </ul>
    <div class="proposal-foot">
      <span>编号 {{ change.change_id || change.id || '—' }}</span>
      <span v-if="change.created_at">提交于 {{ fmtTime(change.created_at) }}</span>
      <router-link to="/approvals" style="color: var(--brand); text-decoration: none">
        前往审批中心 →
      </router-link>
    </div>
  </div>
</template>
