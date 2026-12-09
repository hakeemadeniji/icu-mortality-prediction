/**
 * Hand-built SVG charts (no charting dependency). Conventions: single-series charts carry no
 * legend (the title names the series); 2px lines; recessive grid; thresholds as dashed rules
 * with text labels; hover crosshair + tooltip; text in text inks, never in the series colour.
 */
import { useMemo, useRef, useState, type MouseEvent } from 'react'
import type { Driver, Tier } from '../lib/api'
import { hhmm, TIER_COLOR, TIER_LABEL } from '../lib/format'

const BLUE = '#257de0'
const RED = '#ec4647'
const GRID = '#eceef1'
const AXIS = '#8a8a8a'

/* ---------------------------------------------------------------- sparkline */

/** `domain` fixes the scale so small wobbles are not drawn as dramatic swings. */
export function Sparkline({ values, label, domain, width = 96, height = 26 }: {
  values: (number | null)[]; label: string; domain?: [number, number]; width?: number; height?: number
}) {
  const pts = values.map((v, i) => ({ v, i })).filter((p): p is { v: number; i: number } => p.v !== null)
  if (pts.length < 2) return <span className="muted text-xs">—</span>
  const lo = domain ? domain[0] : Math.min(...pts.map(p => p.v))
  const hi = domain ? Math.max(domain[1], ...pts.map(p => p.v)) : Math.max(...pts.map(p => p.v))
  const span = hi - lo || 1
  const x = (i: number) => 3 + (i / Math.max(values.length - 1, 1)) * (width - 6)
  const y = (v: number) => height - 3 - ((v - lo) / span) * (height - 6)
  const d = pts.map((p, k) => `${k ? 'L' : 'M'}${x(p.i).toFixed(1)},${y(p.v).toFixed(1)}`).join('')
  const last = pts[pts.length - 1]
  return (
    <svg width={width} height={height} role="img" aria-label={label}>
      <title>{label}</title>
      <path d={d} fill="none" stroke="#a3a9b1" strokeWidth={1.5} strokeLinejoin="round" />
      <circle cx={x(last.i)} cy={y(last.v)} r={3} fill={BLUE} stroke="#fff" strokeWidth={1.5} />
    </svg>
  )
}

/* ---------------------------------------------------------------- trend line */

export interface TrendPoint { t: Date; v: number | null }

export function TrendChart({ title, points, yMin, yMax, thresholds = [], format, height = 170 }: {
  title: string; points: TrendPoint[]; yMin: number; yMax: number
  thresholds?: { v: number; label: string }[]; format: (v: number) => string; height?: number
}) {
  const W = 560, H = height, L = 40, R = 86, T = 10, B = 24
  const ref = useRef<SVGSVGElement>(null)
  const [hover, setHover] = useState<number | null>(null)
  const data = useMemo(() => points.filter(p => p.v !== null) as { t: Date; v: number }[], [points])
  if (data.length === 0) return <div className="muted text-sm py-6">No values in the last 12 h.</div>
  const t0 = data[0].t.getTime(), t1 = Math.max(data[data.length - 1].t.getTime(), t0 + 3600e3)
  const x = (t: Date) => L + ((t.getTime() - t0) / (t1 - t0)) * (W - L - R)
  const y = (v: number) => T + (1 - (Math.min(Math.max(v, yMin), yMax) - yMin) / (yMax - yMin)) * (H - T - B)
  const d = data.map((p, i) => `${i ? 'L' : 'M'}${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`).join('')
  const ticks = [yMin, (yMin + yMax) / 2, yMax]
  const xticks = [0, 1 / 3, 2 / 3, 1].map(f => new Date(t0 + f * (t1 - t0)))

  function move(e: MouseEvent<SVGRectElement>) {
    const svg = ref.current
    if (!svg) return
    const r = svg.getBoundingClientRect()
    const px = ((e.clientX - r.left) / r.width) * W
    let best = 0
    data.forEach((p, i) => { if (Math.abs(x(p.t) - px) < Math.abs(x(data[best].t) - px)) best = i })
    setHover(best)
  }
  const h = hover === null ? null : data[hover]
  const last = data[data.length - 1]

  return (
    <figure className="relative">
      <figcaption className="text-sm font-medium mb-1">{title}</figcaption>
      <svg ref={ref} viewBox={`0 0 ${W} ${H}`} className="w-full h-auto" role="img"
           aria-label={`${title}: ${data.length} values, latest ${format(last.v)}`}>
        {ticks.map(v => (
          <g key={v}>
            <line x1={L} x2={W - R} y1={y(v)} y2={y(v)} stroke={GRID} />
            <text x={L - 6} y={y(v) + 4} fontSize={11} fill={AXIS} textAnchor="end">{format(v)}</text>
          </g>
        ))}
        {xticks.map((t, i) => (
          <text key={i} x={x(t)} y={H - 6} fontSize={11} fill={AXIS} textAnchor={i === 0 ? 'start' : i === 3 ? 'end' : 'middle'}>{hhmm(t)}</text>
        ))}
        {thresholds.map(th => (
          <g key={th.label}>
            <line x1={L} x2={W - R} y1={y(th.v)} y2={y(th.v)} stroke="#9aa1a9" strokeDasharray="4 4" />
            <text x={W - R + 6} y={y(th.v) + 4} fontSize={11} fill="#5c5c5c">{th.label}</text>
          </g>
        ))}
        <path d={d} fill="none" stroke={BLUE} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
        <circle cx={x(last.t)} cy={y(last.v)} r={4.5} fill={BLUE} stroke="#fff" strokeWidth={2} />
        {h && (
          <g pointerEvents="none">
            <line x1={x(h.t)} x2={x(h.t)} y1={T} y2={H - B} stroke="#5c5c5c" strokeWidth={1} />
            <circle cx={x(h.t)} cy={y(h.v)} r={4.5} fill={BLUE} stroke="#fff" strokeWidth={2} />
          </g>
        )}
        <rect x={L} y={T} width={W - L - R} height={H - T - B} fill="transparent"
              onMouseMove={move} onMouseLeave={() => setHover(null)} />
      </svg>
      {h && (
        <div className="pointer-events-none absolute top-6 rounded-md border border-line bg-white px-2 py-1 text-xs shadow-sm"
             style={{ left: `${Math.min((x(h.t) / W) * 100, 72)}%` }}>
          <div className="muted">{hhmm(h.t)}</div>
          <div className="font-semibold num">{format(h.v)}</div>
        </div>
      )}
    </figure>
  )
}

/* ---------------------------------------------------------------- risk drivers */

/** Diverging bars of exact per-feature log-odds: right (red) raises risk, left (blue) lowers it. */
export function DriverBars({ drivers, max = 8 }: { drivers: Driver[]; max?: number }) {
  const shown = [...drivers].filter(d => Math.abs(d.log_odds) >= 0.01)
    .sort((a, b) => Math.abs(b.log_odds) - Math.abs(a.log_odds)).slice(0, max)
  if (!shown.length) return <div className="muted text-sm">No input moves the estimate away from baseline.</div>
  const lim = Math.max(...shown.map(d => Math.abs(d.log_odds)), 0.5)
  return (
    <div>
      <div className="flex justify-between text-[11px] muted mb-1 pl-[44%]">
        <span>← lowers risk</span><span>raises risk →</span>
      </div>
      <ul className="space-y-1.5">
        {shown.map(d => {
          const w = (Math.abs(d.log_odds) / lim) * 50
          const pos = d.log_odds > 0
          const or = Math.exp(d.log_odds)
          return (
            <li key={d.feature} className="flex items-center gap-2 text-sm"
                title={`${d.label}: log-odds ${d.log_odds > 0 ? '+' : ''}${d.log_odds.toFixed(2)} (odds ×${or.toFixed(2)})`}>
              <span className="w-[44%] shrink-0 truncate">{d.label}</span>
              <span className="relative h-3 flex-1">
                <span className="absolute inset-y-0 left-1/2 w-px bg-line-strong" />
                <span className="absolute top-0.5 h-2"
                      style={{ background: pos ? RED : BLUE, width: `${w}%`, left: pos ? '50%' : `${50 - w}%`,
                               borderRadius: pos ? '0 4px 4px 0' : '4px 0 0 4px' }} />
              </span>
              <span className="w-14 shrink-0 text-right num text-xs text-ink-2">×{or < 10 ? or.toFixed(2) : or.toFixed(0)}</span>
            </li>
          )
        })}
      </ul>
      <p className="text-[11px] muted mt-2">Odds multiplier for each input versus a patient with normal values. Exact for this logistic model.</p>
    </div>
  )
}

/* ---------------------------------------------------------------- tier mix + meters */

export function TierMix({ mix }: { mix: Partial<Record<Tier, number>> }) {
  const order: Tier[] = ['emergency', 'urgent', 'watch', 'none']
  const total = order.reduce((s, t) => s + (mix[t] ?? 0), 0)
  if (!total) return <div className="muted text-sm">No assessments in the window.</div>
  return (
    <div>
      <div className="flex h-7 w-full gap-[2px] overflow-hidden rounded-md" role="img"
           aria-label={order.map(t => `${TIER_LABEL[t]} ${mix[t] ?? 0}`).join(', ')}>
        {order.filter(t => mix[t]).map(t => (
          <div key={t} style={{ width: `${((mix[t] ?? 0) / total) * 100}%`, background: TIER_COLOR[t] }}
               title={`${TIER_LABEL[t]}: ${mix[t]} (${Math.round(((mix[t] ?? 0) / total) * 100)}%)`} />
        ))}
      </div>
      <ul className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs">
        {order.map(t => (
          <li key={t} className="flex items-center gap-1.5">
            <span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: TIER_COLOR[t] }} />
            {TIER_LABEL[t]} <span className="num muted">{mix[t] ?? 0} · {Math.round(((mix[t] ?? 0) / total) * 100)}%</span>
          </li>
        ))}
      </ul>
    </div>
  )
}

export function MeterList({ rows, format }: { rows: { label: string; value: number }[]; format: (v: number) => string }) {
  return (
    <ul className="space-y-1.5">
      {rows.map(r => (
        <li key={r.label} className="grid grid-cols-[minmax(0,10rem)_1fr_3.5rem] items-center gap-2 text-sm">
          <span className="truncate">{r.label}</span>
          <span className="h-2 rounded-full bg-series-track">
            <span className="block h-2 rounded-full" style={{ width: `${Math.min(r.value, 1) * 100}%`, background: BLUE }} />
          </span>
          <span className="num text-right text-xs text-ink-2">{format(r.value)}</span>
        </li>
      ))}
    </ul>
  )
}
