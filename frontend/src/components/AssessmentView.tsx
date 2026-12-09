/** One assessment, laid out for a clinician: why, what to do, how sure, from what data. */
import type { Result, Score, SeriesPoint } from '../lib/api'
import { FIELD } from '../lib/fields'
import { num, pct, provenance } from '../lib/format'
import { DriverBars, TrendChart } from './charts'
import { Card, Disclaimer, TierBadge, TierIcon } from './ui'

const BAND_TONE: Record<string, string> = {
  critical: 'border-tier-emergency', high: 'border-tier-urgent', medium: 'border-tier-watch',
  moderate: 'border-tier-watch', low: 'border-line-strong', normal: 'border-line-strong',
}

function ScoreCard({ s }: { s: Score }) {
  return (
    <details className={`card border-l-4 ${s.computable ? BAND_TONE[s.band] ?? 'border-line-strong' : 'border-line'} group`}>
      <summary className="cursor-pointer list-none px-3 py-2.5">
        <div className="flex items-baseline justify-between gap-2">
          <span className="font-semibold">{s.name}</span>
          {s.computable
            ? <span className="num text-lg font-semibold">{num(s.score)}<span className="text-xs muted font-normal">{s.max_score ? ` / ${s.max_score}` : ''}</span></span>
            : <span className="chip">not computable</span>}
        </div>
        <div className="text-xs muted">{s.computable ? `${s.band} · ` : ''}{s.target}</div>
        {s.computable && <div className="text-sm mt-1 leading-snug">{s.interpretation}</div>}
        {!s.computable && s.missing.length > 0 && (
          <div className="text-xs mt-1">Needs: {s.missing.map(m => FIELD[m]?.label ?? m).join(', ')}</div>
        )}
      </summary>
      <div className="border-t border-line px-3 py-2 text-xs">
        {s.components.length > 0 && (
          <table className="w-full">
            <tbody>
              {s.components.map((c, i) => (
                <tr key={i} className="border-b border-line last:border-0">
                  <td className="py-1 pr-2">{c.name}</td>
                  <td className="py-1 pr-2 num text-right">{num(c.value)}</td>
                  <td className="py-1 num text-right font-semibold w-10">{c.points ?? ''}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {s.computable && s.missing.length > 0 && <div className="mt-1 muted">Missing (scored as normal): {s.missing.join(', ')}</div>}
        <div className="mt-1.5 muted">Source: {s.reference}</div>
      </div>
    </details>
  )
}

export function AssessmentView({ r, series, thresholds }: {
  r: Result; series?: SeriesPoint[]; thresholds?: Record<string, number>
}) {
  const m = r.model
  const computed = r.assessment.scores.filter(s => s.computable)
  const notComputed = r.assessment.scores.filter(s => !s.computable)
  const th = thresholds ?? { mortality_watch: 0.15, mortality_urgent: 0.3, mortality_emergency: 0.5 }
  const pts = (series ?? []).map(p => ({ t: new Date(p.as_of), news2: p.news2, mortality: p.mortality }))
  const inputs = Object.entries(r.snapshot).filter(([k]) => !['age', 'sex'].includes(k))
  const q = r.quality
  const assessed = r.assessed !== false

  return (
    <div className="space-y-4">
      {/* why + what to do */}
      <div className="grid gap-4 lg:grid-cols-[3fr_2fr]">
        <Card title={assessed ? 'Why this tier' : 'Why there is no result'} right={<TierBadge tier={r.tier} assessed={assessed} />}>
          {!assessed ? (
            <div className="text-sm space-y-1.5">
              <p className="font-medium">There is too little current data to assess this patient.</p>
              <p>{r.vitals?.current.length ?? 0} of 5 core vital signs are current; at least {r.vitals?.required ?? 3} are needed.
                {r.vitals && r.vitals.missing.length > 0 && <> Not current: {r.vitals.missing.join(', ')}.</>}</p>
              <p className="muted">This is not a “no alert” result. Check the patient and the monitoring feed; scores that can still be computed are listed below.</p>
            </div>
          ) : r.reasons.length === 0
            ? <p className="text-sm muted">No rule or threshold is met. Continue routine monitoring.</p>
            : (
              <ul className="space-y-1.5">
                {r.reasons.map(x => (
                  <li key={x.code + x.text} className="flex items-start gap-2 text-sm">
                    <span className="mt-0.5"><TierIcon tier={x.tier} /></span>
                    <span><span className="font-medium">{x.text}</span> <span className="muted text-xs">({x.tier})</span></span>
                  </li>
                ))}
              </ul>
            )}
          {r.actions.length > 0 && (
            <>
              <h3 className="mt-4 mb-1.5 text-[13px] font-semibold uppercase tracking-wide text-ink-2">Suggested next steps</h3>
              <ol className="space-y-2">
                {r.actions.map(a => (
                  <li key={a.code} className="rounded-md bg-canvas px-3 py-2 text-sm">
                    <div className="font-medium">{a.title}</div>
                    <div className="leading-snug">{a.action}</div>
                    <div className="text-xs muted mt-0.5">{a.source}</div>
                  </li>
                ))}
              </ol>
            </>
          )}
        </Card>

        <Card title="Estimated in-hospital mortality">
          {m ? (
            <>
              <div className="flex items-end gap-3">
                <div className="text-5xl font-semibold num leading-none">{pct(m.probability)}</div>
                <div className="text-xs muted pb-1">
                  baseline for a patient with normal values: {pct(m.baseline_probability)}<br />
                  input completeness: {pct(m.completeness)}
                </div>
              </div>
              <div className="mt-4"><DriverBars drivers={m.drivers} /></div>
              {m.missing.length > 0 && (
                <p className="text-xs mt-2"><span className="font-medium">Not available, assumed normal:</span> {m.missing.join(', ')}</p>
              )}
              <p className="text-[11px] muted mt-2 font-mono break-all">{m.model_id} {m.model_version} · sha256 {m.model_sha256.slice(0, 12)}…</p>
            </>
          ) : !assessed
            ? <p className="text-sm muted">Not estimated. With so little current data the estimate would rest on assumed-normal values.</p>
            : <p className="text-sm muted">The mortality model is not loaded; validated scores are still shown.</p>}
        </Card>
      </div>

      {/* trends */}
      {pts.length > 1 && (
        <Card title="Last 12 hours">
          <div className="grid gap-6 md:grid-cols-2">
            <TrendChart title="NEWS2" points={pts.map(p => ({ t: p.t, v: p.news2 }))} yMin={0} yMax={20}
                        thresholds={[{ v: 5, label: '5 urgent' }, { v: 7, label: '7 emergency' }]} format={v => num(v, 0)} />
            <TrendChart title="Estimated mortality" points={pts.map(p => ({ t: p.t, v: p.mortality }))} yMin={0} yMax={1}
                        thresholds={[{ v: th.mortality_watch, label: `${pct(th.mortality_watch)} watch` },
                                     { v: th.mortality_urgent, label: `${pct(th.mortality_urgent)} urgent` },
                                     { v: th.mortality_emergency, label: `${pct(th.mortality_emergency)} emerg.` }]}
                        format={v => pct(v)} />
          </div>
        </Card>
      )}
      {r.trends && r.trends.trends.some(t => t.computable) && (
        <Card title="Trajectory scores">
          <ul className="grid gap-3 md:grid-cols-2">
            {r.trends.trends.filter(t => t.computable).map(t => (
              <li key={t.key} className="rounded-md bg-canvas px-3 py-2 text-sm">
                <div className="font-medium">{t.name} <span className="muted text-xs">· {t.band}</span></div>
                <div className="leading-snug">{t.interpretation}</div>
                <div className="text-xs muted mt-0.5">{t.reference}</div>
              </li>
            ))}
          </ul>
        </Card>
      )}

      {/* scores */}
      <Card title={`Validated scores · ${computed.length} of ${r.assessment.total_scores} computable`}>
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {computed.map(s => <ScoreCard key={s.key} s={s} />)}
        </div>
        {notComputed.length > 0 && (
          <details className="mt-3 text-sm">
            <summary className="cursor-pointer muted">{notComputed.length} not computable with the data available</summary>
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3 mt-2">{notComputed.map(s => <ScoreCard key={s.key} s={s} />)}</div>
          </details>
        )}
      </Card>

      {/* inputs + provenance */}
      <Card title="Inputs used and where they came from">
        <div className="overflow-x-auto">
          <table className="table-clin">
            <thead><tr><th>Parameter</th><th className="text-right">Value</th><th>Unit</th><th>Source</th></tr></thead>
            <tbody>
              {inputs.map(([k, v]) => (
                <tr key={k}>
                  <td>{FIELD[k]?.label ?? k.replace(/_/g, ' ')}</td>
                  <td className="num text-right font-medium">{num(v, 2)}</td>
                  <td className="muted">{FIELD[k]?.unit ?? ''}</td>
                  <td className="text-xs muted">{!r.basis ? 'entered' : r.basis[k] ? provenance(r.basis[k]) : 'derived'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {q && (q.stale.length + q.unit_rejected.length + q.unmapped_codes.length + q.excluded_by_status + q.unvalidated_used + q.notes.length) > 0 && (
          <ul className="mt-3 space-y-0.5 text-xs">
            {q.unvalidated_used > 0 && <li>{q.unvalidated_used} device value(s) used before nurse validation (preliminary).</li>}
            {q.excluded_by_status > 0 && <li>{q.excluded_by_status} result(s) ignored: entered-in-error, cancelled or not yet resulted.</li>}
            {q.stale.length > 0 && <li>Too old to use: {q.stale.join(', ')}.</li>}
            {q.unit_rejected.length > 0 && <li>Rejected for an unconvertible unit: {q.unit_rejected.join(', ')}.</li>}
            {q.unmapped_codes.length > 0 && <li>Codes not recognised: {q.unmapped_codes.slice(0, 8).join(', ')}{q.unmapped_codes.length > 8 ? '…' : ''}</li>}
            {q.notes.map(n => <li key={n}>{n}</li>)}
          </ul>
        )}
        {r.assessment.input_warnings.length > 0 && (
          <ul className="mt-2 text-xs list-disc pl-4">{r.assessment.input_warnings.map(w => <li key={w}>{w}</li>)}</ul>
        )}
      </Card>

      <div className="space-y-1">
        <p className="text-[11px] muted font-mono">
          pipeline {r.pipeline_version} · scoring engine {r.engine_version} · guideline library {r.guideline_library} · input {r.input_hash}
        </p>
        <Disclaimer text={r.assessment.disclaimer} />
      </div>
    </div>
  )
}
