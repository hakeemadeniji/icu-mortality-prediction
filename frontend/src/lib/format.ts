import type { Tier } from './api'

export const TIER_RANK: Record<Tier, number> = { none: 0, watch: 1, urgent: 2, emergency: 3 }

export const TIER_LABEL: Record<Tier, string> = {
  none: 'No alert', watch: 'Watch', urgent: 'Urgent', emergency: 'Emergency',
}

export const TIER_COLOR: Record<Tier, string> = {
  none: '#9aa1a9', watch: '#fbb315', urgent: '#f18a59', emergency: '#dc3c3d',
}

/** Who the alert policy escalates to at each level (mirrors services/alert_policy.py). */
export const ESCALATION = ['assigned nurse', 'charge nurse', 'rapid-response team']

export function pct(p: number | null | undefined, digits = 0): string {
  if (p === null || p === undefined || Number.isNaN(p)) return '—'
  if (p > 0 && p < 0.01) return '<1%'
  return `${(p * 100).toFixed(digits)}%`
}

export function num(v: unknown, digits = 1): string {
  if (v === null || v === undefined || v === '') return '—'
  if (typeof v === 'boolean') return v ? 'Yes' : 'No'
  if (typeof v !== 'number') return String(v)
  return Number.isInteger(v) ? String(v) : String(Number(v.toFixed(digits)))
}

export function ago(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return '—'
  const s = Math.round((now - new Date(iso).getTime()) / 1000)
  if (s < 45) return 'just now'
  const m = Math.round(s / 60)
  if (m < 60) return `${m} min ago`
  const h = Math.round(m / 6) / 10
  if (h < 48) return `${h} h ago`
  return `${Math.round(h / 24)} d ago`
}

export function clock(iso: string | null | undefined): string {
  if (!iso) return '—'
  return new Date(iso).toLocaleString([], { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' })
}

export function hhmm(d: Date): string {
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

export function ageFrom(birth: string | null | undefined): number | null {
  if (!birth) return null
  const b = new Date(birth), n = new Date()
  let a = n.getFullYear() - b.getFullYear()
  if (n.getMonth() < b.getMonth() || (n.getMonth() === b.getMonth() && n.getDate() < b.getDate())) a--
  return a
}

export function sexShort(s: string | null | undefined): string {
  if (!s) return ''
  const v = s.toLowerCase()
  return v.startsWith('m') ? 'M' : v.startsWith('f') ? 'F' : s
}

/** Where a value came from, in words a clinician recognises. */
export function provenance(src: string | undefined): string {
  if (!src) return '—'
  const hl7 = /^HL7:([0-9a-f]+)#OBX-(\d+)$/.exec(src)
  if (hl7) return `HL7 v2 feed · msg ${hl7[1].slice(0, 6)} · OBX ${hl7[2]}`
  return src.replace(/^urn:uuid:/, 'FHIR ')
}
