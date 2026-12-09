// SMART EHR-launch check: drives a real headless browser through launch -> authorize -> token ->
// FHIR reads -> ICU-MP evaluation, and reports what happened. No dependencies (Node >= 22).
//
//   node deploy/tools/smart_launch_check.mjs "<launch url>" [screenshot.png]
//
// <launch url> is what the EHR would open, e.g.
//   https://icu-mp.example/launch?iss=https://ehr.example/fhir/R4&launch=abc123
// The EHR test environment must be set to skip its interactive login, or the check stops there
// and prints the login page. Set BROWSER to a Chrome or Edge executable if it is not found.
//
// Environment: BROWSER (path to Chrome or Edge), BROWSER_ARGS (extra flags, e.g. --no-sandbox in CI),
// EXPECT (text that must appear on the result page, e.g. EXPECT="Emergency").
//
// Exit code 0 = the launch completed and the app showed a result (an assessment, or "not assessed"
// when the test patient has no current data); 1 = it showed an error or never finished.

import { spawn } from 'node:child_process'
import { existsSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const [launchUrl, shot] = process.argv.slice(2)
if (!launchUrl) { console.error('usage: smart_launch_check.mjs "<launch url>" [screenshot.png]'); process.exit(2) }

const browser = process.env.BROWSER || [
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser', '/usr/bin/microsoft-edge',
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
].find(existsSync)
if (!browser) { console.error('No Chrome or Edge found; set BROWSER.'); process.exit(2) }

const port = 9300 + Math.floor(Math.random() * 400)
const profile = mkdtempSync(join(tmpdir(), 'icump-smart-'))
const proc = spawn(browser, ['--headless=new', '--disable-gpu', `--remote-debugging-port=${port}`,
  `--user-data-dir=${profile}`, '--window-size=1440,1800', ...(process.env.BROWSER_ARGS ?? '').split(' ').filter(Boolean),
  'about:blank'], { stdio: 'ignore' })
const sleep = ms => new Promise(r => setTimeout(r, ms))

async function pageSocket() {
  for (let i = 0; i < 150; i++) {   // up to 30 s: a busy machine starts the browser slowly
    try {
      const tabs = await (await fetch(`http://127.0.0.1:${port}/json`)).json()
      const tab = tabs.find(t => t.type === 'page')
      if (tab) return tab.webSocketDebuggerUrl
    } catch { /* not up yet */ }
    await sleep(200)
  }
  throw new Error('browser did not start')
}

let exitCode = 1
try {
  const ws = new WebSocket(await pageSocket())
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej })
  let id = 0
  const pending = new Map()
  const consoleErrors = [], failed = [], visited = [], requests = new Map()
  ws.onmessage = ev => {
    const m = JSON.parse(ev.data)
    if (m.id && pending.has(m.id)) { pending.get(m.id)(m.result ?? m.error); pending.delete(m.id); return }
    const p = m.params
    if (m.method === 'Page.frameNavigated' && !p.frame.parentId) visited.push(p.frame.url.split('?')[0])
    if (m.method === 'Runtime.consoleAPICalled' && p.type === 'error') consoleErrors.push(p.args.map(a => a.value ?? a.description).join(' '))
    if (m.method === 'Log.entryAdded' && p.entry.level === 'error') consoleErrors.push(`${p.entry.text} ${p.entry.url ?? ''}`)
    if (m.method === 'Network.requestWillBeSent') requests.set(p.requestId, `${p.request.method} ${p.request.url.split('?')[0]}`)
    if (m.method === 'Network.responseReceived' && p.response.status >= 400) failed.push(`${p.response.status} ${requests.get(p.requestId)}`)
    if (m.method === 'Network.loadingFailed' && !p.canceled) failed.push(`${p.errorText} ${requests.get(p.requestId)}`)
  }
  const send = (method, params = {}) => new Promise(res => { pending.set(++id, res); ws.send(JSON.stringify({ id, method, params })) })
  const text = async () => (await send('Runtime.evaluate', { expression: 'document.body ? document.body.innerText : ""', returnByValue: true }))?.result?.value ?? ''

  for (const d of ['Page', 'Runtime', 'Network', 'Log']) await send(`${d}.enable`)
  await send('Page.navigate', { url: launchUrl })

  let body = '', outcome = 'timeout'
  for (let i = 0; i < 120; i++) {           // up to 60 s
    await sleep(500)
    body = await text()
    // headings are rendered in capitals, so match without regard to case
    if (/could not load data/i.test(body)) { outcome = 'error'; break }
    if (/why this tier/i.test(body)) { outcome = 'assessment'; break }
    if (/why there is no result/i.test(body)) { outcome = 'not assessed (the EHR returned too little current data)'; break }
  }
  await sleep(500)
  body = await text()

  console.log('Outcome:      ', outcome)
  console.log('Pages visited:', [...new Set(visited)].join('  ->  '))
  console.log('FHIR/API calls:', [...new Set([...requests.values()].filter(r => /fhir|\/api\/|token|smart-configuration/.test(r)))].length)
  for (const r of [...new Set([...requests.values()].filter(r => /fhir|\/api\/|token|smart-configuration/.test(r)))]) console.log('   ', r)
  console.log('Failed requests:', failed.length ? '' : 'none'); failed.forEach(f => console.log('   ', f))
  console.log('Console errors: ', consoleErrors.length ? '' : 'none'); consoleErrors.forEach(e => console.log('   ', e))
  console.log('--- page text (first 1200 characters) ---')
  console.log(body.replace(/\n{2,}/g, '\n').slice(0, 1200))
  if (shot) {
    const m = await send('Page.getLayoutMetrics')
    const h = Math.min(Math.ceil(m.cssContentSize?.height ?? 1800), 6000)
    await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: h, deviceScaleFactor: 1, mobile: false })
    const png = await send('Page.captureScreenshot', { format: 'png' })
    writeFileSync(shot, Buffer.from(png.data, 'base64'))
    console.log('Screenshot:', shot)
  }
  exitCode = outcome === 'error' || outcome === 'timeout' ? 1 : 0
  if (process.env.EXPECT && !body.includes(process.env.EXPECT)) {
    console.log(`Expected text not found on the page: "${process.env.EXPECT}"`)
    exitCode = 1
  }
  ws.close()
} catch (e) {
  console.error('check failed:', e.message)
} finally {
  proc.kill()
  await sleep(400)
  try { rmSync(profile, { recursive: true, force: true }) } catch { /* browser still releasing files */ }
}
process.exit(exitCode)
