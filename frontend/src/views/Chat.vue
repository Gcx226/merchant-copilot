<script setup>
import DOMPurify from 'dompurify'
import { marked } from 'marked'
import { Plus, Promotion } from '@element-plus/icons-vue'
import { nextTick, onActivated, ref } from 'vue'

import { listChanges, streamChat } from '@/api'
import ProposalCard from '@/components/ProposalCard.vue'

marked.setOptions({ breaks: true, gfm: true })

const messages = ref([])
const input = ref('')
const busy = ref(false)
const sessionId = ref(null)
const proposalStatus = ref({})
const logEl = ref(null)

const suggestions = [
  '哪些 SKU 库存风险最高？',
  'SKU-006 最近 30 天卖了多少？',
  'SKU-006 库存太高，给一个降价方案（提案，需审批）',
]

const memoryLabels = { preference: '偏好', fact: '事实', constraint: '约束' }

function renderMd(text) {
  return DOMPurify.sanitize(marked.parse(text || ''))
}

function toolArgText(tool) {
  const args = tool.arguments || {}
  const parts = Object.entries(args).map(([key, value]) => {
    const shown = typeof value === 'object' ? JSON.stringify(value) : String(value)
    return `${key}=${shown}`
  })
  return parts.join(' ').slice(0, 80)
}

async function scrollToBottom() {
  await nextTick()
  if (logEl.value) logEl.value.scrollTop = logEl.value.scrollHeight
}

async function syncProposals() {
  try {
    const data = await listChanges()
    const map = {}
    for (const change of data.changes) map[change.id] = change.status
    proposalStatus.value = map
  } catch {
    // 状态同步失败不打断对话，审批中心仍是权威视图
  }
}

async function send(text) {
  const message = (text ?? input.value).trim()
  if (!message || busy.value) return
  messages.value.push({ role: 'user', text: message })
  const assistant = {
    role: 'assistant', text: '', tools: [], proposals: [], citations: [],
    memories: [], error: '', done: false,
  }
  messages.value.push(assistant)
  input.value = ''
  busy.value = true
  scrollToBottom()

  try {
    await streamChat({
      message,
      sessionId: sessionId.value,
      onEvent: (event) => {
        switch (event.type) {
          case 'session':
            sessionId.value = event.session_id
            break
          case 'text_delta':
          case 'token':
            assistant.text += event.text || ''
            break
          case 'tool_call':
            assistant.tools.push({ name: event.name, arguments: event.arguments })
            break
          case 'change_proposal':
            assistant.proposals.push(event.change || {})
            break
          case 'tool_result':
            assistant.citations.push(...(event.citations || []))
            break
          case 'memory_saved':
            // 重复保存不再追加芯片（避免刷屏），事件本身仍会到达
            if (event.duplicate) break
            assistant.memories.push({
              content: event.content,
              category: event.category,
              duplicate: event.duplicate,
            })
            break
          case 'error':
            assistant.error = event.message || '模型调用失败'
            break
          case 'turn_complete':
            assistant.done = true
            break
          case 'DONE':
            assistant.done = true
            break
          default:
            break
        }
        scrollToBottom()
      },
    })
  } catch (e) {
    assistant.error = e.message || '请求失败'
  } finally {
    assistant.done = true
    busy.value = false
    scrollToBottom()
    syncProposals()
  }
}

function newSession() {
  if (busy.value) return
  messages.value = []
  sessionId.value = null
  input.value = ''
}

// 会话状态随组件 keep-alive 常驻；每次回到本页重新同步提案状态
onActivated(syncProposals)
</script>

<template>
  <div class="chat-wrap">
    <el-card class="chat-card" shadow="never">
      <div
        style="display: flex; align-items: center; justify-content: space-between; padding: 12px 20px; border-bottom: 1px solid #eef1f6"
      >
        <div style="display: flex; align-items: center; gap: 10px">
          <el-tag type="success" effect="plain" round>在线</el-tag>
          <span style="font-size: 12px; color: #93a1b5">
            {{ sessionId ? `会话 ${sessionId.slice(0, 8)}` : '新会话' }}
          </span>
        </div>
        <el-button size="small" :icon="Plus" :disabled="busy" @click="newSession">新建会话</el-button>
      </div>

      <div ref="logEl" class="chat-log">
        <div v-if="!messages.length" class="chat-empty">
          <div class="hero-title">问经营，不让模型动价格</div>
          <div style="font-size: 13px">查库存、看趋势、拟方案——任何写操作只会生成待审批提案。</div>
          <div class="suggestions">
            <span v-for="s in suggestions" :key="s" class="suggestion" @click="send(s)">{{ s }}</span>
          </div>
        </div>

        <template v-for="(m, index) in messages" :key="index">
          <div v-if="m.role === 'user'" class="msg-row user">
            <div class="bubble user">{{ m.text }}</div>
          </div>
          <div v-else class="msg-row">
            <div class="bubble assistant">
              <div v-if="m.tools.length" class="tool-strip">
                <span v-for="(tool, i) in m.tools" :key="i" class="tool-chip">
                  <b>{{ tool.name }}</b> {{ toolArgText(tool) }}
                </span>
              </div>
              <div v-if="m.citations.length" class="cite-strip">
                <span v-for="(c, i) in m.citations" :key="i" class="cite-chip">
                  {{ c.doc }} · {{ c.section }}
                </span>
              </div>
              <div v-if="m.memories.length" class="memory-strip">
                <span v-for="(mem, i) in m.memories" :key="i" class="memory-chip">
                  {{ mem.duplicate
                    ? '已存在，无需重复记录'
                    : `已记住：[${memoryLabels[mem.category] || mem.category}] ${mem.content}` }}
                </span>
              </div>
              <div v-if="m.done && m.text" class="md" v-html="renderMd(m.text)"></div>
              <div v-else-if="m.text" style="white-space: pre-wrap">{{ m.text }}</div>
              <div v-else-if="!m.done" style="color: #93a1b5; font-size: 13px">
                <el-icon class="is-loading"><Promotion /></el-icon> 正在思考…
              </div>
              <ProposalCard
                v-for="proposal in m.proposals"
                :key="proposal.change_id"
                :change="proposal"
                :status="proposalStatus[proposal.change_id]"
              />
              <el-alert
                v-if="m.error"
                class="msg-error"
                type="error"
                :title="m.error"
                :closable="false"
                show-icon
              />
            </div>
          </div>
        </template>
      </div>

      <div class="chat-input">
        <div class="chat-input-row">
          <el-input
            v-model="input"
            type="textarea"
            :autosize="{ minRows: 1, maxRows: 5 }"
            resize="none"
            placeholder="例如：SKU-006 库存太高，给我一个降价方案（只会生成待审批提案）"
            @keydown.enter.exact.prevent="send()"
          />
          <el-button type="primary" size="large" :loading="busy" @click="send()">发送</el-button>
        </div>
        <div class="input-hint">Enter 发送 · Shift + Enter 换行 · 模型无法让任何变更直接生效</div>
      </div>
    </el-card>
  </div>
</template>
