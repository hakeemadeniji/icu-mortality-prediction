/** The unit worklist: every monitored patient, sickest first, with alert state. */
import { useMemo, useState } from 'react'
import { api, post, type Alert, type Tier, type WorklistRow } from '../lib/api'
import { ageFrom, ago, ESCALATION, num, pct, sexShort, TIER_LABEL, TIER_RANK } from '../lib/format'
import { usePoll } from '../lib/hooks'
import { Link, navigate } from '../router'
import { Sparkline } from '../components/charts'
import { ErrorBox, Loading, Stat, TierBadge, TierIcon } from '../components/ui'

interface WL { patients: WorklistRow[]; generated_at: string; alerts_visible: boolean }

function AlertCell({ a, onAck }: { a: Alert | null; onAck: (id: string) => void }) {
  if (!a || a.status === 'resolved') return <span className="muted text-xs">—</span>
  if (a.status === 'acknowledged')
    return <span className="text-xs">Acknowledged{a.acknowledged_by ? ` by ${a.acknowledged_by}` : ''}<br /><span className="muted">{ago(a.acknowledged_at)}</span></span>
  return (
    <div className="flex flex-col items-start gap-1">
      <span className="text-xs">
        <span className="font-semibold">Active</span> {ago(a.created_at)}
        {a.escalation_level > 0 && <><br /><span className="muted">escalated to {ESCALATION[Math.min(a.escalation_level, 2)]}</span></>}
      </span>
      <button className="btn-quiet !py-0.5 !px-2 !text-xs" onClick={e => { e.stopPropagation(); onAck(a.id) }}>Acknowledge</button>
    </div>
  )
}

/** A quiet row that current data do not support: too few vital signs, or nothing new at all. */
const unassessed = (r: WL['patients'][number]) => (r.tier ?? 'none') === 'none' && r.as_of !== null && (!r.assessed || r.stale)

export default function Worklist() {
  const { data, error, at, refresh } = usePoll(() => api<WL>('/api/v1/patients'), 30_000)
  const [unit, setUnit] = useState('all')
  const [ackError, setAckError] = useState<unknown>(null)

  const units = useMemo(() => [...new Set((data?.patients ?? []).map(p => p.unit).filter(Boolean))] as string[], [data])
  const rows = useMemo(() => {
    const ps = (data?.patients ?? []).filter(p => unit === 'all' || p.unit === unit)
    return [...ps].sort((a, b) =>
      TIER_RANK[b.tier ?? 'none'] - TIER_RANK[a.tier ?? 'none'] || (b.mortality ?? 0) - (a.mortality ?? 0))
  }, [data, unit])
  const counts = useMemo(() => {
    const c: Record<Tier, number> = { emergency: 0, urgent: 0, watch: 0, none: 0 }
    rows.forEach(r => { if (!unassessed(r)) c[r.tier ?? 'none']++ })
    return c
  }, [rows])
  const notAssessed = rows.filter(unassessed).length
  const open = rows.filter(r => r.alert?.status === 'active').length

  async function ack(id: string) {
    try { await post(`/api/v1/alerts/${id}/acknowledge`); setAckError(null); refresh() } catch (e) { setAckError(e) }
  }

  if (error && !data) return <ErrorBox error={error} onRetry={refresh} />
  if (!data) return <Loading what="Loading the unit" />

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">Unit worklist</h1>
          <p className="text-sm muted">{rows.length} patients · sorted by alert tier, then estimated mortality · refreshes every 30 s
            {at && <> · updated {ago(new Date(at).toISOString())}</>}</p>
        </div>
        <div className="flex items-center gap-2">
          {units.length > 1 && (
            <label className="text-sm flex items-center gap-2">Unit
              <select className="input !w-auto" value={unit} onChange={e => setUnit(e.target.value)}>
                <option value="all">All units</option>
                {units.map(u => <option key={u} value={u}>{u}</option>)}
              </select>
            </label>
          )}
          <button className="btn-quiet" onClick={refresh}>Refresh</button>
        </div>
      </div>

      {!data.alerts_visible && (
        <div className="card px-4 py-2 text-sm border-tier-watch bg-[#fffaf0]">
          Silent mode: alerts are computed and recorded but not sent to staff (local validation period).
        </div>
      )}
      {ackError ? <ErrorBox error={ackError} /> : null}

      <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
        {(['emergency', 'urgent', 'watch', 'none'] as Tier[]).map(t => (
          <Stat key={t} label={TIER_LABEL[t]} value={counts[t]} accent={<TierIcon tier={t} />}
                sub={t === 'none' && notAssessed > 0 ? `+ ${notAssessed} not assessed (no current data)` : undefined} />
        ))}
        <Stat label="Unacknowledged alerts" value={open} sub={open ? 'awaiting acknowledgement' : 'none waiting'} />
      </div>

      <div className="card overflow-x-auto">
        <table className="table-clin">
          <thead>
            <tr>
              <th>Bed</th><th>Patient</th><th>Tier</th>
              <th className="text-right">NEWS2</th><th className="text-right">SOFA</th>
              <th className="text-right">Est. mortality</th><th>NEWS2, 12 h</th><th>Summary</th><th>Alert</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(p => {
              const age = ageFrom(p.birth_date)
              return (
                <tr key={p.key} className="cursor-pointer hover:bg-canvas" onClick={() => navigate(`/patient/${encodeURIComponent(p.key)}`)}>
                  <td className="whitespace-nowrap font-medium">{p.unit ? `${p.unit} ` : ''}{p.bed ?? ''}</td>
                  <td className="whitespace-nowrap">
                    <Link href={`/patient/${encodeURIComponent(p.key)}`} className="font-medium text-brand-dark hover:underline">{p.name ?? p.key}</Link>
                    <div className="text-xs muted">{[age !== null ? `${age} y` : null, sexShort(p.sex)].filter(Boolean).join(' · ')}</div>
                  </td>
                  <td><TierBadge tier={p.tier} assessed={!unassessed(p)} /></td>
                  <td className="num text-right font-medium">{num(p.news2, 0)}</td>
                  <td className="num text-right">{num(p.sofa, 0)}</td>
                  <td className="num text-right font-medium">{pct(p.mortality)}</td>
                  <td><Sparkline values={p.trend.map(t => t.news2)} domain={[0, 16]} label={`NEWS2 over 12 h for ${p.name ?? p.key}: latest ${num(p.news2, 0)}`} /></td>
                  <td className="text-xs max-w-[28rem] leading-snug">{p.summary ?? <span className="muted">Awaiting data</span>}
                    {p.as_of && (p.stale
                      ? <div className="font-semibold">No new data since {ago(p.as_of)}</div>
                      : <div className="muted">data as of {ago(p.as_of)}</div>)}</td>
                  <td><AlertCell a={p.alert} onAck={ack} /></td>
                </tr>
              )
            })}
            {rows.length === 0 && <tr><td colSpan={9} className="text-center muted py-8">No patients on the census.</td></tr>}
          </tbody>
        </table>
      </div>
      {error ? <p className="text-xs text-[#b42318]">Last refresh failed; showing data from {ago(at ? new Date(at).toISOString() : null)}.</p> : null}
    </div>
  )
}
