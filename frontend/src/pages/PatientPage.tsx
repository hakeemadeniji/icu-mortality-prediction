/** One patient: header, alert, full explained assessment, 12 h trends, alert history. */
import { useState } from 'react'
import { api, post, type PatientDetail, type Summary } from '../lib/api'
import { ageFrom, ago, clock, ESCALATION, pct, sexShort, TIER_LABEL } from '../lib/format'
import { usePoll } from '../lib/hooks'
import { Link } from '../router'
import { AssessmentView } from '../components/AssessmentView'
import { Card, ErrorBox, Loading, TierBadge, TierIcon } from '../components/ui'

export default function PatientPage({ id, summary }: { id: string; summary: Summary | null }) {
  const { data, error, refresh } = usePoll(
    () => api<PatientDetail>(`/api/v1/patients/${encodeURIComponent(id)}`), 30_000, [id])
  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState<unknown>(null)

  async function act(path: string) {
    setBusy(true)
    try { await post(path); setActionError(null); await refresh() } catch (e) { setActionError(e) } finally { setBusy(false) }
  }

  if (error && !data) return <ErrorBox error={error} onRetry={refresh} />
  if (!data) return <Loading what="Loading patient" />
  const { patient: p, latest: r, alerts } = data
  const active = alerts.find(a => a.status === 'active')
  const age = ageFrom(p.birth_date)

  return (
    <div className="space-y-4">
      <nav className="text-sm"><Link href="/" className="text-brand-dark hover:underline">← Worklist</Link></nav>

      <section className="card px-4 py-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="text-xl font-semibold">{p.display_name ?? p.key}</h1>
            <div className="text-sm muted">
              {[p.unit && `${p.unit} ${p.bed ?? ''}`.trim(), age !== null && `${age} y`, sexShort(p.sex), p.mrn && `MRN ${p.mrn}`,
                p.status !== 'active' && p.status].filter(Boolean).join(' · ')}
            </div>
          </div>
          <div className="flex items-center gap-3">
            {r && <TierBadge tier={r.tier} large assessed={r.assessed !== false && !data.stale} />}
            <button className="btn-quiet" disabled={busy} onClick={() => act(`/api/v1/patients/${encodeURIComponent(id)}/rescore`)}>Rescore now</button>
          </div>
        </div>
        {r && (
          <p className="mt-2 text-[15px] leading-snug">{r.summary}
            <span className="text-xs muted"> · data as of {clock(r.as_of)} ({ago(r.as_of)})</span></p>
        )}
        {r && data.stale && (
          <p className="mt-2 rounded-md border border-tier-watch bg-[#fffaf0] px-3 py-1.5 text-sm">
            <span className="font-semibold">No new data since {clock(r.as_of)} ({ago(r.as_of)}).</span> The result below describes
            the patient at that time, not now. Check the patient and the monitoring feed.
          </p>
        )}
      </section>

      {actionError ? <ErrorBox error={actionError} /> : null}

      {active && (
        <section role="alert" className="card flex flex-wrap items-center justify-between gap-3 border-l-4 px-4 py-3"
                 style={{ borderLeftColor: active.tier === 'emergency' ? '#dc3c3d' : active.tier === 'urgent' ? '#f18a59' : '#fbb315' }}>
          <div className="flex items-start gap-2">
            <span className="mt-1"><TierIcon tier={active.tier} size={16} /></span>
            <div>
              <div className="font-semibold">{TIER_LABEL[active.tier]} alert · raised {ago(active.created_at)}
                {active.escalation_level > 0 && <> · escalated to {ESCALATION[Math.min(active.escalation_level, 2)]}</>}</div>
              <div className="text-sm"><span className="muted">Raised for:</span> {active.summary}</div>
            </div>
          </div>
          <button className="btn-primary" disabled={busy} onClick={() => act(`/api/v1/alerts/${active.id}/acknowledge`)}>Acknowledge</button>
        </section>
      )}

      {r ? <AssessmentView r={r} series={data.series} thresholds={summary?.policy} />
         : <Card><p className="text-sm muted">No observations received yet for this patient.</p></Card>}

      <Card title="Alert history">
        {alerts.length === 0 ? <p className="text-sm muted">No alerts raised.</p> : (
          <div className="overflow-x-auto">
            <table className="table-clin">
              <thead><tr><th>Raised</th><th>Tier</th><th>Reason</th><th>Status</th><th>Escalation</th></tr></thead>
              <tbody>
                {alerts.map(a => (
                  <tr key={a.id}>
                    <td className="whitespace-nowrap">{clock(a.created_at)}</td>
                    <td><TierBadge tier={a.tier} /></td>
                    <td className="text-xs leading-snug max-w-[32rem]">{a.summary}</td>
                    <td className="text-xs whitespace-nowrap">{a.status}
                      {a.acknowledged_at && <div className="muted">by {a.acknowledged_by} · {clock(a.acknowledged_at)}</div>}
                      {a.resolved_at && <div className="muted">resolved {clock(a.resolved_at)}</div>}</td>
                    <td className="text-xs">{a.escalation_level ? ESCALATION[Math.min(a.escalation_level, 2)] : ESCALATION[0]}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {r?.model && <p className="text-xs muted mt-2">Latest estimate {pct(r.model.probability)}; alert tiers follow the institution's configured policy.</p>}
      </Card>
    </div>
  )
}
