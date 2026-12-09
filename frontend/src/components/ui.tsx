import type { ReactNode } from 'react'
import type { Tier } from '../lib/api'
import { TIER_COLOR, TIER_LABEL } from '../lib/format'

/** Tier shape differs as well as colour, so the tier never depends on colour vision. */
export function TierIcon({ tier, size = 14 }: { tier: Tier; size?: number }) {
  const c = TIER_COLOR[tier]
  const s = size
  const common = { width: s, height: s, viewBox: '0 0 16 16', 'aria-hidden': true as const }
  switch (tier) {
    case 'emergency': // octagon with bar
      return (<svg {...common}><path d="M5 1h6l4 4v6l-4 4H5l-4-4V5z" fill={c} /><rect x="7" y="4" width="2" height="5.5" rx="1" fill="#fff" /><circle cx="8" cy="11.6" r="1.1" fill="#fff" /></svg>)
    case 'urgent': // diamond
      return (<svg {...common}><path d="M8 1l7 7-7 7-7-7z" fill={c} /><rect x="7" y="4.2" width="2" height="5" rx="1" fill="#fff" /><circle cx="8" cy="11.2" r="1.1" fill="#fff" /></svg>)
    case 'watch': // triangle
      return (<svg {...common}><path d="M8 1.5l7 12.5H1z" fill={c} /><rect x="7.1" y="6" width="1.8" height="4.2" rx=".9" fill="#191919" /><circle cx="8" cy="12" r=".95" fill="#191919" /></svg>)
    default: // ring
      return (<svg {...common}><circle cx="8" cy="8" r="5.5" fill="none" stroke={c} strokeWidth="2" /></svg>)
  }
}

/**
 * "No alert" is shown only when current data support it. With too few current vital signs, or no
 * new data at all, a quiet result is labelled "Not assessed" (dashed outline, different shape).
 */
export function TierBadge({ tier, large = false, assessed = true }: { tier: Tier | null | undefined; large?: boolean; assessed?: boolean }) {
  if (!tier) return <span className="muted text-sm">Not scored</span>
  if (tier === 'none' && !assessed) {
    const s = large ? 16 : 13
    return (
      <span className={`inline-flex items-center gap-1.5 rounded-md border border-dashed border-ink-2 bg-white font-semibold text-ink ${large ? 'px-2.5 py-1 text-sm' : 'px-2 py-0.5 text-xs'}`}>
        <svg width={s} height={s} viewBox="0 0 16 16" aria-hidden><circle cx="8" cy="8" r="5.5" fill="none" stroke="#5c5c5c" strokeWidth="2" strokeDasharray="2.6 2.2" /></svg>
        Not assessed
      </span>
    )
  }
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-md border font-semibold text-ink ${large ? 'px-2.5 py-1 text-sm' : 'px-2 py-0.5 text-xs'}`}
      style={{ borderColor: TIER_COLOR[tier], background: `${TIER_COLOR[tier]}1f` }}
    >
      <TierIcon tier={tier} size={large ? 16 : 13} />
      {TIER_LABEL[tier]}
    </span>
  )
}

export function Card({ title, right, children, className = '' }: { title?: ReactNode; right?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`card ${className}`}>
      {(title || right) && (
        <div className="flex items-center justify-between gap-3 pr-4">
          {title ? <h2 className="card-h">{title}</h2> : <span />}
          {right}
        </div>
      )}
      <div className="px-4 pb-4">{children}</div>
    </section>
  )
}

export function Stat({ label, value, sub, accent }: { label: ReactNode; value: ReactNode; sub?: ReactNode; accent?: ReactNode }) {
  return (
    <div className="card px-4 py-3">
      <div className="flex items-center gap-1.5 text-xs font-medium text-ink-2">{accent}{label}</div>
      <div className="mt-1 text-2xl font-semibold num">{value}</div>
      {sub && <div className="text-xs muted mt-0.5">{sub}</div>}
    </div>
  )
}

export function ErrorBox({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const msg = error instanceof Error ? error.message : String(error)
  return (
    <div role="alert" className="card border-tier-emergency/50 bg-[#fdf1f1] px-4 py-3 text-sm">
      <div className="font-semibold">Could not load data</div>
      <div className="muted mt-0.5">{msg}</div>
      {onRetry && <button className="btn-quiet mt-2" onClick={onRetry}>Try again</button>}
    </div>
  )
}

export function Loading({ what = 'Loading' }: { what?: string }) {
  return <div className="muted text-sm py-8 text-center" aria-live="polite">{what}…</div>
}

export function Disclaimer({ text }: { text?: string }) {
  return (
    <p className="text-xs muted leading-relaxed">
      {text ?? 'Decision support for qualified clinicians. It does not replace clinical judgement, and it is not a validated medical device until cleared for use in your jurisdiction.'}
    </p>
  )
}
