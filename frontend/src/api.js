export async function jsonFetch(url, options = {}) {
  const resp = await fetch(url, options)
  const data = await resp.json().catch(() => null)
  if (!resp.ok) {
    const err = new Error((data && data.detail) || `请求失败（${resp.status}）`)
    err.status = resp.status
    err.data = data
    throw err
  }
  return data
}

export const getOverview = () => jsonFetch('/api/overview')

export const getTrend = (days = 30) => jsonFetch(`/api/sales/trend?days=${days}`)

export const getProducts = (params = {}) =>
  jsonFetch(`/api/products?${new URLSearchParams(params)}`)

export const listChanges = (status) =>
  jsonFetch('/changes' + (status ? `?status=${encodeURIComponent(status)}` : ''))

export const approveChange = (id, approver) =>
  jsonFetch(`/changes/${id}/approve`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ approver }),
  })

export const rejectChange = (id, approver, reason) =>
  jsonFetch(`/changes/${id}/reject`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ approver, reason }),
  })

export const health = () => jsonFetch('/health')

export const listMemories = (limit = 50) => jsonFetch(`/api/memories?limit=${limit}`)

export const deleteMemory = (id) =>
  jsonFetch(`/api/memories/${encodeURIComponent(id)}`, { method: 'DELETE' })

export const listConversations = (limit = 50) =>
  jsonFetch(`/api/conversations?limit=${limit}`)

export const getConversation = (id) =>
  jsonFetch(`/api/conversations/${encodeURIComponent(id)}`)

export const deleteConversation = (id) =>
  jsonFetch(`/api/conversations/${encodeURIComponent(id)}`, { method: 'DELETE' })

// POST /chat 逐帧消费 SSE：每帧 `data: {json}\n\n`，以 `data: [DONE]` 收尾。
// 以流方式解码（stream: true），避免多字节中文被网络分块切断。
export async function streamChat({ message, sessionId, onEvent }) {
  const resp = await fetch('/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ message, session_id: sessionId || undefined }),
  })
  if (!resp.ok) {
    const data = await resp.json().catch(() => null)
    throw new Error((data && data.detail) || `对话请求失败（${resp.status}）`)
  }

  const reader = resp.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    let boundary
    while ((boundary = buffer.indexOf('\n\n')) >= 0) {
      const frame = buffer.slice(0, boundary)
      buffer = buffer.slice(boundary + 2)
      const line = frame.split('\n').find((l) => l.startsWith('data:'))
      if (!line) continue
      const payload = line.slice(5).trim()
      if (payload === '[DONE]') {
        onEvent({ type: 'DONE' })
        continue
      }
      try {
        onEvent(JSON.parse(payload))
      } catch {
        // 半帧/脏帧不打断整条流
      }
    }
  }
}
