import { useCallback, useEffect, useRef, useState } from 'react'

/** Fetch now and every `everyMs` while the tab is visible; keeps the last good data on error. */
export function usePoll<T>(load: () => Promise<T>, everyMs: number | null, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [at, setAt] = useState<number | null>(null)
  const loadRef = useRef(load)
  loadRef.current = load

  const refresh = useCallback(async () => {
    try {
      const d = await loadRef.current()
      setData(d); setError(null); setAt(Date.now())
    } catch (e) {
      setError(e)
    }
  }, [])

  useEffect(() => {
    setData(null); setError(null)
    refresh()
    if (!everyMs) return
    const id = window.setInterval(() => { if (document.visibilityState === 'visible') refresh() }, everyMs)
    const onVis = () => { if (document.visibilityState === 'visible') refresh() }
    document.addEventListener('visibilitychange', onVis)
    return () => { window.clearInterval(id); document.removeEventListener('visibilitychange', onVis) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps)

  return { data, error, at, refresh }
}
