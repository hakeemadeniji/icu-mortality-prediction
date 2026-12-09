/**
 * SMART on FHIR EHR launch (IF-09). /launch is registered with the EHR as the launch URL and
 * /app as the redirect URI. The patient's data is read from the EHR with the clinician's own
 * token, evaluated statelessly by ICU-MP, and shown inside the EHR frame.
 */
import { useEffect, useState } from 'react'
import { api, post, setApiToken, type Result, type Summary } from '../lib/api'
import { beginLaunch, completeLaunch, gatherContext, type SmartConfig, type SmartSession } from '../lib/smart'
import { AssessmentView } from '../components/AssessmentView'
import { Card, ErrorBox, Loading, TierBadge } from '../components/ui'

// Each launch step must run once even when React runs effects twice (StrictMode, development).
let redirecting: Promise<string> | null = null
let session: Promise<SmartSession> | null = null

export function Launch() {
  const [error, setError] = useState<unknown>(null)
  useEffect(() => {
    (async () => {
      try {
        redirecting ??= api<SmartConfig>('/api/v1/smart/config')
          .then(cfg => beginLaunch(new URLSearchParams(window.location.search), cfg))
        window.location.replace(await redirecting)
      } catch (e) { setError(e) }
    })()
  }, [])
  return error ? <ErrorBox error={error} /> : <Loading what="Connecting to the EHR" />
}

interface Ctx { name: string; birth?: string; sex?: string; result: Result & { fhir_writeback_preview?: unknown } }

export function SmartApp({ summary }: { summary: Summary | null }) {
  const [stage, setStage] = useState('Signing in')
  const [ctx, setCtx] = useState<Ctx | null>(null)
  const [error, setError] = useState<unknown>(null)

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        session ??= completeLaunch(new URLSearchParams(window.location.search))
        const s = await session
        window.history.replaceState(null, '', '/app') // drop the one-time code from the address bar
        if (s.idToken) setApiToken(s.idToken)
        setStage('Reading the chart')
        const bundle = await gatherContext(s)
        setStage('Evaluating')
        const result = await post<Ctx['result']>('/api/v1/fhir/evaluate', bundle)
        const pt = bundle.entry[0].resource
        const nm = (pt.name ?? [])[0] ?? {}
        if (!cancelled) setCtx({ name: [nm.family, (nm.given ?? []).join(' ')].filter(Boolean).join(', ') || `Patient/${pt.id}`,
                                 birth: pt.birthDate, sex: pt.gender, result })
      } catch (e) { if (!cancelled) setError(e) }
    })()
    return () => { cancelled = true }
  }, [])

  if (error) return <ErrorBox error={error} />
  if (!ctx) return <Loading what={stage} />
  const r = ctx.result
  return (
    <div className="space-y-4">
      <section className="card px-4 py-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="text-xl font-semibold">{ctx.name}</h1>
            <div className="text-sm muted">{[ctx.birth && `born ${ctx.birth}`, ctx.sex].filter(Boolean).join(' · ')} · launched from the EHR</div>
          </div>
          <TierBadge tier={r.tier} large assessed={r.assessed !== false} />
        </div>
        <p className="mt-2 text-[15px] leading-snug">{r.summary}</p>
      </section>
      <AssessmentView r={r} thresholds={summary?.policy} />
      {r.fhir_writeback_preview ? (
        <Card title="What ICU-MP would write back to the chart">
          <details>
            <summary className="cursor-pointer text-sm muted">FHIR transaction Bundle: Observations, RiskAssessment, Provenance (+ Flag and Task when urgent)</summary>
            <pre className="mt-2 max-h-96 overflow-auto rounded-md bg-canvas p-3 text-[11px]">{JSON.stringify(r.fhir_writeback_preview, null, 2)}</pre>
          </details>
        </Card>
      ) : null}
    </div>
  )
}
