/** Governance: versions, policy, live performance and drift, the audit chain, the review queue. */
import { api, type Summary, type Tier } from '../lib/api'
import { clock, num, pct } from '../lib/format'
import { usePoll } from '../lib/hooks'
import { MeterList, TierMix } from '../components/charts'
import { Card, ErrorBox, Loading, Stat } from '../components/ui'

interface Monitoring {
  window: string; assessments_24h: number; tier_mix_24h: Partial<Record<Tier, number>>
  alerts_24h: number; alerts_per_patient_day: number | null; median_minutes_to_acknowledge: number | null
  input_missing_rate_24h: Record<string, number>; mortality_psi_vs_prior_7d: number | null
  shadow: { n: number; mean_abs_difference: number } | null
  performance_on_known_outcomes: { n: number; events: number; auroc: number | null; brier: number; [k: string]: unknown } | null
}
interface AuditRow { seq: number; ts: string; actor: string; action: string; entity: string; outcome: string; detail: string; hash: string }
interface Verify { intact: boolean; rows_checked: number; head?: string; broken_at_seq?: number }
interface Card_ { model_id: string; version: string; created: string; outcome: string; method: string
  training: { source: string; synthetic: boolean; n: number; events: number }
  metrics: { auroc: number; auroc_95ci: [number, number]; brier: number; calibration_slope: number; calibration_intercept: number
    comparators?: Record<string, number | null> }
  notes?: string[] }

const POLICY_LABEL: Record<string, string> = {
  mortality_watch: 'Mortality: watch at', mortality_urgent: 'Mortality: urgent at', mortality_emergency: 'Mortality: emergency at',
  suppress_minutes: 'Repeat-alert suppression (min)', resolve_after: 'Lower readings to resolve', escalate_minutes: 'Escalate if unacknowledged (min)',
  max_escalation: 'Highest escalation level',
}

function psiWord(v: number | null) {
  if (v === null) return 'not enough history'
  return v < 0.1 ? 'stable' : v < 0.25 ? 'moderate shift; review' : 'major shift; investigate'
}

export default function Governance({ summary }: { summary: Summary | null }) {
  const mon = usePoll(() => api<Monitoring>('/api/v1/governance/monitoring'), 60_000)
  const audit = usePoll(() => api<{ rows: AuditRow[] }>('/api/v1/governance/audit?n=25'), 60_000)
  const verify = usePoll(() => api<Verify>('/api/v1/governance/audit/verify'), null)
  const review = usePoll(() => api<{ items: { id: number; received_at: string; source: string; reason: string }[] }>('/api/v1/governance/review-queue'), 60_000)
  const card = usePoll(() => api<Card_>('/api/v1/model/card'), null)

  if (!summary) return <Loading />
  const m = mon.data
  const c = summary.counts

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold">Governance</h1>
        <p className="text-sm muted">For the clinical safety officer, informatics and the device quality team. Read-only; every view is audited.</p>
      </div>

      <div className="grid grid-cols-2 gap-3 md:grid-cols-6">
        <Stat label="Patients monitored" value={c.patients_active ?? 0} />
        <Stat label="Assessments (all time)" value={c.assessments ?? 0} />
        <Stat label="Open alerts" value={c.alerts_open ?? 0} sub={`${c.alerts_total ?? 0} raised in total`} />
        <Stat label="Alerts per patient-day" value={m ? num(m.alerts_per_patient_day, 2) : '…'} sub="last 24 h" />
        <Stat label="Median time to acknowledge" value={m?.median_minutes_to_acknowledge != null ? `${num(m.median_minutes_to_acknowledge, 0)} min` : '—'} sub="last 24 h" />
        <Stat label="Interface review queue" value={c.review_queue ?? 0} sub="messages needing a human" />
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Live monitoring · last 24 h">
          {mon.error && !m ? <ErrorBox error={mon.error} /> : !m ? <Loading /> : (
            <div className="space-y-5">
              <div>
                <h3 className="text-sm font-medium mb-1.5">Tier mix of {m.assessments_24h} assessments</h3>
                <TierMix mix={m.tier_mix_24h} />
              </div>
              <div>
                <h3 className="text-sm font-medium mb-1.5">Model inputs missing (share of assessments)</h3>
                <MeterList format={v => pct(v)} rows={Object.entries(m.input_missing_rate_24h).sort((a, b) => b[1] - a[1]).slice(0, 10)
                  .map(([k, v]) => ({ label: k.replace(/_/g, ' '), value: v }))} />
              </div>
              <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
                <dt className="muted">Mortality drift (PSI vs prior 7 d)</dt>
                <dd>{m.mortality_psi_vs_prior_7d === null ? psiWord(null) : `${num(m.mortality_psi_vs_prior_7d, 3)} · ${psiWord(m.mortality_psi_vs_prior_7d)}`}</dd>
                <dt className="muted">Challenger (shadow) model</dt>
                <dd>{m.shadow ? `${m.shadow.n} paired runs, mean |difference| ${pct(m.shadow.mean_abs_difference, 1)}` : 'none configured'}</dd>
                <dt className="muted">Performance on recorded outcomes</dt>
                <dd>{m.performance_on_known_outcomes
                  ? `n=${m.performance_on_known_outcomes.n}, events ${m.performance_on_known_outcomes.events}, AUROC ${num(m.performance_on_known_outcomes.auroc, 3)}, Brier ${num(m.performance_on_known_outcomes.brier, 3)}`
                  : 'no outcomes recorded yet (POST /api/v1/governance/outcomes)'}</dd>
              </dl>
            </div>
          )}
        </Card>

        <Card title="Versions and alert policy">
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
            <dt className="muted">Pipeline</dt><dd className="font-mono">{summary.versions.pipeline}</dd>
            <dt className="muted">Mortality model</dt><dd className="font-mono">{summary.versions.model}</dd>
            <dt className="muted">Model SHA-256</dt><dd className="font-mono text-xs break-all">{summary.versions.model_sha256}</dd>
            <dt className="muted">Challenger</dt><dd className="font-mono">{summary.versions.challenger ?? '—'}</dd>
            <dt className="muted">Guideline library</dt><dd className="font-mono">{summary.versions.guideline_library}</dd>
            <dt className="muted">Authentication</dt><dd>{summary.auth_mode}</dd>
            <dt className="muted">Alerts to staff</dt><dd>{summary.alerts_visible ? 'on' : 'silent (validation period)'}</dd>
            <dt className="muted">FHIR write-back</dt><dd>{summary.fhir_write_back ? 'on' : 'off'}</dd>
          </dl>
          <h3 className="text-sm font-medium mt-4 mb-1">Alert policy</h3>
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
            {Object.entries(summary.policy).map(([k, v]) => (
              <div key={k} className="contents"><dt className="muted">{POLICY_LABEL[k] ?? k}</dt>
                <dd className="num">{k.startsWith('mortality') ? pct(v) : v}</dd></div>
            ))}
          </dl>
          {summary.model_notes.length > 0 && (
            <ul className="mt-3 text-xs list-disc pl-4 space-y-0.5">{summary.model_notes.map(n => <li key={n}>{n}</li>)}</ul>
          )}
        </Card>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Model card">
          {!card.data ? <Loading /> : (
            <div className="text-sm space-y-2">
              <p><span className="font-medium">{card.data.model_id} {card.data.version}</span> · {card.data.method}. Outcome: {card.data.outcome}.</p>
              <p>Training data: {card.data.training.source}. Events {card.data.training.events} of {card.data.training.n}.</p>
              <p>Out-of-sample AUROC <span className="num font-medium">{num(card.data.metrics.auroc, 3)}</span> (95% CI {num(card.data.metrics.auroc_95ci[0], 3)}–{num(card.data.metrics.auroc_95ci[1], 3)}),
                Brier {num(card.data.metrics.brier, 3)}, calibration slope {num(card.data.metrics.calibration_slope, 2)}, intercept {num(card.data.metrics.calibration_intercept, 2)}.</p>
              {card.data.notes?.map(n => <p key={n} className="text-xs font-medium text-[#8a5a00]">{n}</p>)}
              <p className="text-xs muted">Full card: <a className="text-brand-dark underline" href="/api/v1/model/card">/api/v1/model/card</a> (JSON) and docs/MODEL_CARD.md.</p>
            </div>
          )}
        </Card>

        <Card title="Audit trail" right={verify.data && (
          <span className={`chip ${verify.data.intact ? '' : '!bg-[#fdf1f1] !text-[#b42318]'}`}>
            {verify.data.intact ? `✓ hash chain intact · ${verify.data.rows_checked} entries` : `✗ chain broken at entry ${verify.data.broken_at_seq}`}
          </span>)}>
          {!audit.data ? <Loading /> : (
            <div className="max-h-80 overflow-y-auto">
              <table className="table-clin text-xs">
                <thead><tr><th>#</th><th>Time</th><th>Actor</th><th>Action</th><th>Entity</th></tr></thead>
                <tbody>
                  {audit.data.rows.map(a => (
                    <tr key={a.seq} title={`hash ${a.hash}\n${a.detail}`}>
                      <td className="num">{a.seq}</td><td className="whitespace-nowrap">{clock(a.ts)}</td>
                      <td>{a.actor}</td><td>{a.action}</td><td className="font-mono">{a.entity}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      </div>

      <Card title="Interface review queue">
        {!review.data ? <Loading /> : review.data.items.length === 0
          ? <p className="text-sm muted">Empty: every inbound message parsed and mapped.</p>
          : (
            <table className="table-clin text-xs">
              <thead><tr><th>Received</th><th>Source</th><th>Reason</th></tr></thead>
              <tbody>{review.data.items.map(i => <tr key={i.id}><td>{clock(i.received_at)}</td><td>{i.source}</td><td>{i.reason}</td></tr>)}</tbody>
            </table>
          )}
      </Card>
    </div>
  )
}
