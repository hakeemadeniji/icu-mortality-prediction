import { useEffect, useState } from 'react'
import { api, type Summary } from './lib/api'
import { usePath } from './router'
import { Layout } from './components/Layout'
import { Card } from './components/ui'
import Worklist from './pages/Worklist'
import PatientPage from './pages/PatientPage'
import Calculator from './pages/Calculator'
import Governance from './pages/Governance'
import { Launch, SmartApp } from './pages/Smart'

export default function App() {
  const path = usePath()
  const [summary, setSummary] = useState<Summary | null>(null)
  const smart = path === '/launch' || path === '/app'

  useEffect(() => {
    if (path === '/launch') return // nothing to show before the redirect to the EHR
    api<Summary>('/api/v1/governance/summary').then(setSummary).catch(() => setSummary(null))
  }, [path === '/launch'])

  let page
  if (path === '/') page = <Worklist />
  else if (path.startsWith('/patient/')) page = <PatientPage id={decodeURIComponent(path.slice('/patient/'.length))} summary={summary} />
  else if (path === '/calculator') page = <Calculator summary={summary} />
  else if (path === '/governance') page = <Governance summary={summary} />
  else if (path === '/launch') page = <Launch />
  else if (path === '/app') page = <SmartApp summary={summary} />
  else page = <Card title="Not found"><p className="text-sm">There is no page at {path}.</p></Card>

  return <Layout summary={summary} embedded={smart}>{page}</Layout>
}
