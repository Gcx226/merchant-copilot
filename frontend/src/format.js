const STATUS = {
  pending: { label: '待审批', tag: 'warning' },
  applied: { label: '已通过', tag: 'success' },
  rejected: { label: '已驳回', tag: 'info' },
}

export function statusMeta(status) {
  return STATUS[status] || { label: status || '未知', tag: 'info' }
}

export function kindLabel(kind) {
  if (kind === 'price') return '调价'
  if (kind === 'promo') return '促销'
  return kind || '变更'
}

export function money(n) {
  const num = Number(n)
  if (!Number.isFinite(num)) return '—'
  return `¥${num.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
}

export function percent(ratio) {
  const num = Number(ratio)
  if (!Number.isFinite(num)) return '—'
  return `${(num * 100).toFixed(1)}%`
}

export function signedPercent(n) {
  const num = Number(n)
  if (!Number.isFinite(num)) return '—'
  return `${num > 0 ? '+' : ''}${num.toFixed(1)}%`
}

export function supplyDays(d) {
  return d === null || d === undefined ? '—' : `${d} 天`
}

export function changeSummary(change) {
  const payload = (change && change.payload) || {}
  if (change.kind === 'price') {
    return `${change.sku} 调价至 ${money(payload.new_price)}`
  }
  if (change.kind === 'promo') {
    return `${change.sku} 促销：预算 ${money(payload.budget)} · ${payload.duration_days} 天`
  }
  return change.sku || ''
}

export function fmtTime(iso) {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return String(iso)
  const pad = (v) => String(v).padStart(2, '0')
  return `${d.getMonth() + 1}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}
