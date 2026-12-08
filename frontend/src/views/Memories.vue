<script setup>
import { Delete, Refresh } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { onActivated, ref } from 'vue'

import { deleteMemory, listMemories } from '@/api'
import { fmtTime } from '@/format'

const rows = ref([])
const loading = ref(false)

const labels = { preference: '偏好', fact: '事实', constraint: '约束' }
const tagTypes = { preference: 'primary', fact: 'info', constraint: 'warning' }

async function load() {
  loading.value = true
  try {
    const data = await listMemories()
    rows.value = data.items
  } catch (e) {
    ElMessage.error(e.message)
  } finally {
    loading.value = false
  }
}

async function remove(row) {
  try {
    await deleteMemory(row.id)
    ElMessage.success('已删除，该记忆不再进入后续对话')
    load()
  } catch (e) {
    ElMessage.error(e.message)
  }
}

onActivated(load)
</script>

<template>
  <div>
    <div class="filter-bar">
      <div style="font-size: 13px; color: #6b7c93">
        记忆由对话中的模型写入；删除后下一轮对话即不再包含该条（软删除留痕）。
      </div>
      <el-button :icon="Refresh" @click="load">刷新</el-button>
    </div>

    <el-card shadow="never">
      <el-empty
        v-if="!loading && !rows.length"
        description="还没有长期记忆——在对话中告诉我你的偏好，我会记住"
      />
      <el-table v-else v-loading="loading" :data="rows" row-key="id">
        <el-table-column label="内容" min-width="320">
          <template #default="{ row }">{{ row.content }}</template>
        </el-table-column>
        <el-table-column label="分类" width="100">
          <template #default="{ row }">
            <el-tag size="small" effect="plain" :type="tagTypes[row.category] || 'info'">
              {{ labels[row.category] || row.category }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="记录时间" width="120">
          <template #default="{ row }">
            <span class="mono">{{ fmtTime(row.created_at) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="110">
          <template #default="{ row }">
            <el-popconfirm title="删除后该记忆不再生效，确认删除？" @confirm="remove(row)">
              <template #reference>
                <el-button size="small" type="danger" plain :icon="Delete">删除</el-button>
              </template>
            </el-popconfirm>
          </template>
        </el-table-column>
      </el-table>
    </el-card>
  </div>
</template>
