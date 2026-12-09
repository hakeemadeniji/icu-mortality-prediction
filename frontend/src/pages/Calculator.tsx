/** Bedside calculator: enter values by hand, run the full pipeline. Nothing is stored except an audit line. */
import { useState, type FormEvent } from 'react'
import { post, type Result, type Summary } from '../lib/api'
import { EXAMPLE, GROUPS, type Field } from '../lib/fields'
import { AssessmentView } from '../components/AssessmentView'
import { Card, ErrorBox } from '../components/ui'

type Values = Record<string, string | boolean>

function Input({ f, v, set }: { f: Field; v: string | boolean | undefined; set: (v: string | boolean) => void }) {
  if (f.kind === 'bool')
    return (
      <label className="flex items-center gap-2 text-sm py-1">
        <input type="checkbox" className="h-4 w-4 accent-brand" checked={v === true} onChange={e => set(e.target.checked)} />
        {f.label}
      </label>
    )
  return (
    <label className="block">
      <span className="label">{f.label}{f.unit ? <span className="font-normal"> ({f.unit})</span> : null}</span>
      {f.kind === 'select'
        ? <select className="input" value={(v as string) ?? ''} onChange={e => set(e.target.value)}>
            {f.options!.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </select>
        : <input className="input" type="number" inputMode="decimal" min={f.min} max={f.max} step={f.step ?? 'any'}
                 value={(v as string) ?? ''} onChange={e => set(e.target.value)} />}
    </label>
  )
}

function toSnapshot(values: Values): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  for (const g of GROUPS) for (const f of g.fields) {
    const v = values[f.key]
    if (v === undefined || v === '' || v === false) continue
    out[f.key] = f.kind === 'number' ? Number(v) : v
  }
  return out
}

export default function Calculator({ summary }: { summary: Summary | null }) {
  const [values, setValues] = useState<Values>({})
  const [result, setResult] = useState<Result | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    try {
      setResult(await post<Result>('/api/v1/evaluate', { snapshot: toSnapshot(values) }))
      setError(null)
      setTimeout(() => document.getElementById('result')?.scrollIntoView({ behavior: 'smooth' }), 50)
    } catch (err) { setError(err) } finally { setBusy(false) }
  }

  function example() {
    setValues(Object.fromEntries(Object.entries(EXAMPLE).map(([k, v]) => [k, typeof v === 'boolean' ? v : String(v)])))
    setResult(null)
  }

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold">Bedside calculator</h1>
        <p className="text-sm muted max-w-3xl">
          Enter whatever is available. Every validated score that can be computed is computed, and missing inputs are reported rather than guessed.
          Results are not stored in the patient record; only an audit line with the input hash is kept.
        </p>
      </div>
      <form onSubmit={submit} className="space-y-4">
        <div className="grid gap-4 lg:grid-cols-2">
          {GROUPS.map(g => (
            <Card key={g.title} title={g.title}>
              <div className={`grid gap-x-3 gap-y-2 ${g.fields.every(f => f.kind === 'bool') ? 'sm:grid-cols-2' : 'grid-cols-2 sm:grid-cols-3'}`}>
                {g.fields.map(f => <Input key={f.key} f={f} v={values[f.key]} set={v => setValues(s => ({ ...s, [f.key]: v }))} />)}
              </div>
            </Card>
          ))}
        </div>
        <div className="flex flex-wrap gap-2">
          <button type="submit" className="btn-primary" disabled={busy}>{busy ? 'Calculating…' : 'Calculate'}</button>
          <button type="button" className="btn-quiet" onClick={example}>Load example values</button>
          <button type="button" className="btn-quiet" onClick={() => { setValues({}); setResult(null) }}>Clear</button>
        </div>
      </form>
      {error ? <ErrorBox error={error} /> : null}
      {result && (
        <div id="result" className="space-y-3 pt-2">
          <Card><p className="text-[15px]">{result.summary}</p></Card>
          <AssessmentView r={result} thresholds={summary?.policy} />
        </div>
      )}
    </div>
  )
}
