/** Typed client for the ICU-MP service (same origin in production). */

export type Tier = 'none' | 'watch' | 'urgent' | 'emergency'

export interface Component { name: string; value: number | boolean | string | null; points: number | null }

export interface Score {
  key: string; name: string; target: string
  score: number | null; max_score: number | null
  band: string; interpretation: string
  components: Component[]; reference: string
  computable: boolean; missing: string[]
}

export interface Trend {
  key: string; name: string; target: string
  value: number | null; band: string; interpretation: string
  components: Component[]; reference: string; computable: boolean
}

export interface Driver { feature: string; label: string; value: number; log_odds: number }

export interface ModelOut {
  probability: number; logit: number; baseline_probability: number
  drivers: Driver[]; missing: string[]; completeness: number
  model_id: string; model_version: string; model_sha256: string
}

export interface Reason { tier: Tier; code: string; text: string }
export interface Action { code: string; title: string; action: string; source: string }

export interface Quality {
  mapped_observations: number; excluded_by_status: number; unvalidated_used: number
  unmapped_codes: string[]; unit_rejected: string[]; stale: string[]; missing: string[]; notes: string[]
}

export interface Result {
  pipeline_version: string; engine_version: string; guideline_library: string; input_hash: string
  snapshot: Record<string, number | boolean | string>
  assessment: {
    overall_risk: string; scores: Score[]; computed_count: number; total_scores: number
    input_warnings: string[]; disclaimer: string
    intended_use: { intended_use: string; intended_users: string; population: string; not_for: string }
  }
  trends?: { n_timepoints: number; hours_span: number; overall_trend_risk: string; trends: Trend[] } | null
  model: ModelOut | null
  tier: Tier; reasons: Reason[]; actions: Action[]
  /** false = too few current vital signs to say "no alert"; the mortality estimate is then withheld */
  assessed?: boolean
  vitals?: { current: string[]; missing: string[]; required: number; sufficient: boolean }
  fired_components: { score: string; component: string; value: unknown; points: number }[]
  summary: string
  quality?: Quality; basis?: Record<string, string>; as_of?: string
  fhir_writeback_preview?: unknown
}

export interface Alert {
  id: string; patient_key: string; tier: Tier; reason_code: string; summary: string
  status: 'active' | 'acknowledged' | 'resolved'
  created_at: string; last_sent_at: string; escalation_level: number
  acknowledged_at: string | null; acknowledged_by: string | null; resolved_at: string | null
}

export interface WorklistRow {
  key: string; name: string | null; unit: string | null; bed: string | null
  sex: string | null; birth_date: string | null
  tier: Tier | null; mortality: number | null; news2: number | null; sofa: number | null
  summary: string | null; as_of: string | null
  assessed: boolean; stale: boolean
  trend: { t: string; news2: number | null; mortality: number | null }[]
  alert: Alert | null
}

export interface Patient {
  key: string; mrn: string | null; fhir_id: string | null; display_name: string | null
  birth_date: string | null; sex: string | null; unit: string | null; bed: string | null
  encounter_ref: string | null; status: string; admitted_at: string | null; updated_at: string
}

export interface SeriesPoint { as_of: string; tier: Tier; mortality: number | null; news2: number | null; sofa: number | null }

export interface PatientDetail { patient: Patient; latest: Result | null; stale: boolean; series: SeriesPoint[]; alerts: Alert[] }

export interface Summary {
  versions: { pipeline: string; model: string; model_sha256: string; guideline_library: string; challenger: string | null }
  policy: Record<string, number>
  alerts_visible: boolean; auth_mode: string; fhir_write_back: boolean; demo_mode: boolean
  counts: Record<string, number>
  model_notes: string[]
}

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message) }
}

// A bearer token is attached when one is set: the id_token from a SMART launch, or nothing when
// the service sits behind an OIDC-aware reverse proxy that injects the header itself.
let token: string | null = null
export function setApiToken(t: string | null) { token = t }

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json', ...(init.headers as Record<string, string>) }
  if (init.body && !headers['Content-Type']) headers['Content-Type'] = 'application/json'
  if (token) headers.Authorization = `Bearer ${token}`
  const res = await fetch(path, { ...init, headers })
  if (!res.ok) {
    let detail = res.statusText
    try { const j = await res.json(); detail = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail ?? j) } catch { /* not JSON */ }
    throw new ApiError(res.status, detail)
  }
  return res.json() as Promise<T>
}

export const post = <T,>(path: string, body?: unknown) =>
  api<T>(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) })
