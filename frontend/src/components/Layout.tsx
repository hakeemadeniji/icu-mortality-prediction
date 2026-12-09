import type { ReactNode } from 'react'
import type { Summary } from '../lib/api'
import { Link, usePath } from '../router'

const NAV = [
  { href: '/', label: 'Worklist' },
  { href: '/calculator', label: 'Calculator' },
  { href: '/governance', label: 'Governance' },
]

export function Logo() {
  return (
    <span className="flex items-center gap-2">
      <svg width="26" height="26" viewBox="0 0 32 32" aria-hidden><rect width="32" height="32" rx="7" fill="#1b64be" /><path d="M5 17h6l3-8 4 15 3-7h6" fill="none" stroke="#fff" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" /></svg>
      <span className="font-semibold tracking-tight">ICU-MP</span>
    </span>
  )
}

export function Layout({ summary, embedded = false, children }: { summary: Summary | null; embedded?: boolean; children: ReactNode }) {
  const path = usePath()
  return (
    <div className="min-h-screen flex flex-col">
      {summary?.demo_mode && (
        <div className="bg-[#fff6dd] border-b border-[#f1d58a] px-4 py-1 text-center text-xs">
          <strong>Demonstration mode.</strong> Synthetic patients (ZZTEST). The risk model was trained on a small open ICU demonstration dataset (eICU-CRD demo) and is not clinically validated. Not for clinical use.
        </div>
      )}
      <header className="bg-white border-b border-line">
        <div className="mx-auto max-w-[1400px] px-4 h-12 flex items-center gap-6">
          <Link href="/" aria-label="ICU-MP worklist"><Logo /></Link>
          {!embedded && (
            <nav className="flex gap-1" aria-label="Main">
              {NAV.map(n => {
                const active = n.href === '/' ? path === '/' || path.startsWith('/patient/') : path.startsWith(n.href)
                return (
                  <Link key={n.href} href={n.href} aria-current={active ? 'page' : undefined}
                        className={`rounded-md px-3 py-1.5 text-sm font-medium ${active ? 'bg-brand-tint text-brand-dark' : 'text-ink-2 hover:text-ink hover:bg-canvas'}`}>
                    {n.label}
                  </Link>
                )
              })}
            </nav>
          )}
          <div className="ml-auto text-xs muted hidden md:block font-mono">
            {summary && <>model {summary.versions.model} · guidelines {summary.versions.guideline_library}</>}
          </div>
        </div>
      </header>
      <main className="flex-1 mx-auto w-full max-w-[1400px] px-4 py-5">{children}</main>
      <footer className="border-t border-line bg-white">
        <div className="mx-auto max-w-[1400px] px-4 py-3 text-[11px] muted">
          ICU-MP 2.0 · Clinical decision support for qualified ICU clinicians. It informs and does not replace clinical judgement.
          Use only as cleared in your jurisdiction and configured by your institution.
        </div>
      </footer>
    </div>
  )
}
