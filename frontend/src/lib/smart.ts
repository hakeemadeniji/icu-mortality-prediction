/**
 * SMART App Launch 2.2 — EHR launch, public client, PKCE (S256). Kept small and dependency-free
 * on purpose. The access token lives in memory only; nothing is written to localStorage.
 *
 *   EHR  --(iss, launch)-->  /launch  --redirect-->  EHR authorize  --(code, state)-->  /app
 *   /app  --code + verifier-->  token endpoint  -->  access_token, patient, id_token
 */

export interface SmartConfig { client_id: string; scope: string }

export interface SmartSession {
  iss: string; accessToken: string; idToken?: string
  patient: string; encounter?: string; scope: string
}

interface Pending { iss: string; verifier: string; tokenEndpoint: string; redirectUri: string; clientId: string }

const KEY = (state: string) => `icump.smart.${state}`

function b64url(bytes: Uint8Array): string {
  let s = ''
  bytes.forEach(c => { s += String.fromCharCode(c) })
  return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
}

function random(n = 32): string {
  return b64url(crypto.getRandomValues(new Uint8Array(n)))
}

async function challenge(verifier: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier))
  return b64url(new Uint8Array(digest))
}

/** A clinician must never be left on a spinner: every call to the EHR gives up after 30 seconds. */
const EHR_TIMEOUT_MS = 30_000

async function ehrFetch(url: string, init: RequestInit, what: string): Promise<Response> {
  try {
    return await fetch(url, { ...init, signal: AbortSignal.timeout(EHR_TIMEOUT_MS) })
  } catch (e) {
    if (e instanceof DOMException && (e.name === 'TimeoutError' || e.name === 'AbortError'))
      throw new Error(`The EHR did not answer within ${EHR_TIMEOUT_MS / 1000} seconds (${what}). Relaunch the app from the EHR; if it happens again, report it to IT.`)
    throw new Error(`Could not reach the EHR (${what}). Relaunch the app from the EHR; if it happens again, report it to IT.`)
  }
}

/**
 * Some EHRs publish resource scopes in `scopes_supported` but only in the SMART v1 spelling
 * (patient/Observation.read) or as write-capable supersets (patient/Observation.crus), and not
 * the v2 spelling this app requests (patient/Observation.rs). Oracle Health's provider-persona
 * discovery document is like that for Patient, Observation, Condition and Encounter. For each
 * requested resource scope that the EHR does not list, ask for its v1 equivalent when that one is
 * listed (v1 `.read` = v2 `.rs`). Never widen to a scope that can write; if no equivalent is listed,
 * keep the request as it is and let the EHR decide. EHRs that list no resource scopes (Epic) are untouched.
 */
export function adaptScopes(requested: string, supported?: string[]): { scope: string; changes: string[] } {
  const listed = new Set(supported ?? [])
  if (![...listed].some(s => /^(patient|user|system)\//.test(s))) return { scope: requested, changes: [] }
  const changes: string[] = []
  const scope = requested.split(/\s+/).filter(Boolean).map(sc => {
    const m = /^((?:patient|user)\/[A-Za-z]+)\.rs$/.exec(sc)
    if (!m || listed.has(sc) || !listed.has(`${m[1]}.read`)) return sc
    changes.push(`${sc} -> ${m[1]}.read`)
    return `${m[1]}.read`
  }).join(' ')
  return { scope, changes }
}

async function discover(iss: string): Promise<{ authorization_endpoint: string; token_endpoint: string; code_challenge_methods_supported?: string[]; scopes_supported?: string[] }> {
  const res = await ehrFetch(`${iss.replace(/\/$/, '')}/.well-known/smart-configuration`, { headers: { Accept: 'application/json' } }, 'SMART configuration')
  if (!res.ok) throw new Error(`SMART discovery failed at ${iss} (${res.status})`)
  return res.json()
}

/** Step 1, at /launch?iss=…&launch=… : redirect the browser to the EHR's authorize endpoint. */
export async function beginLaunch(params: URLSearchParams, cfg: SmartConfig): Promise<string> {
  const iss = params.get('iss')
  const launch = params.get('launch')
  if (!iss) throw new Error('Missing "iss": this page must be opened by the EHR (SMART EHR launch).')
  const conf = await discover(iss)
  if (conf.code_challenge_methods_supported && !conf.code_challenge_methods_supported.includes('S256'))
    throw new Error('The EHR does not support PKCE S256, which SMART App Launch 2 requires.')
  const verifier = random(48)
  const state = random(24)
  const redirectUri = `${window.location.origin}/app`
  const pending: Pending = { iss, verifier, tokenEndpoint: conf.token_endpoint, redirectUri, clientId: cfg.client_id }
  sessionStorage.setItem(KEY(state), JSON.stringify(pending))
  const q = new URLSearchParams({
    response_type: 'code', client_id: cfg.client_id, redirect_uri: redirectUri,
    scope: adaptScopes(cfg.scope, conf.scopes_supported).scope, state, aud: iss, code_challenge: await challenge(verifier), code_challenge_method: 'S256',
  })
  if (launch) q.set('launch', launch)
  return `${conf.authorization_endpoint}?${q}`
}

/** Step 2, at /app?code=…&state=… : exchange the code (once) for a token and the patient context. */
export async function completeLaunch(params: URLSearchParams): Promise<SmartSession> {
  const err = params.get('error')
  if (err) throw new Error(`The EHR declined the launch: ${params.get('error_description') || err}`)
  const code = params.get('code'), state = params.get('state')
  if (!code || !state) throw new Error('Missing authorization code: relaunch the app from the EHR.')
  const raw = sessionStorage.getItem(KEY(state))
  if (!raw) throw new Error('Unknown or expired launch state: relaunch the app from the EHR.')
  sessionStorage.removeItem(KEY(state))
  const p: Pending = JSON.parse(raw)
  const res = await ehrFetch(p.tokenEndpoint, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded', Accept: 'application/json' },
    body: new URLSearchParams({ grant_type: 'authorization_code', code, redirect_uri: p.redirectUri,
      client_id: p.clientId, code_verifier: p.verifier }),
  }, 'sign-in')
  if (!res.ok) throw new Error(`Token exchange failed (${res.status}).`)
  const t = await res.json()
  if (!t.patient) throw new Error('The EHR did not supply a patient context (launch/patient scope).')
  return { iss: p.iss, accessToken: t.access_token, idToken: t.id_token, patient: t.patient,
           encounter: t.encounter, scope: t.scope ?? '' }
}

async function fhirGet(s: SmartSession, url: string): Promise<any> {
  const full = url.startsWith('http') ? url : `${s.iss.replace(/\/$/, '')}/${url}`
  const res = await ehrFetch(full, { headers: { Authorization: `Bearer ${s.accessToken}`, Accept: 'application/fhir+json' } },
                             url.split(/[/?]/)[0])
  if (!res.ok) throw new Error(`FHIR ${res.status} on ${url.split('?')[0]}`)
  return res.json()
}

async function searchAll(s: SmartSession, url: string, maxPages = 5): Promise<any[]> {
  const out: any[] = []
  let next: string | undefined = url
  for (let i = 0; next && i < maxPages; i++) {
    const b: any = await fhirGet(s, next)
    for (const e of b.entry ?? []) if (e.resource && e.search?.mode !== 'outcome') out.push(e.resource)
    next = (b.link ?? []).find((l: any) => l.relation === 'next')?.url
  }
  return out
}

/** The same data the CDS Hooks prefetch asks for, gathered with the user's own token. */
export async function gatherContext(s: SmartSession): Promise<{ resourceType: 'Bundle'; type: 'collection'; entry: { resource: any }[] }> {
  const pid = encodeURIComponent(s.patient)
  const since = new Date(Date.now() - 24 * 3600e3).toISOString().slice(0, 19) + 'Z'
  const [patient, vitals, labs, conditions, meds, encounter] = await Promise.all([
    fhirGet(s, `Patient/${pid}`),
    searchAll(s, `Observation?patient=${pid}&category=vital-signs&date=ge${since}&_count=200`),
    searchAll(s, `Observation?patient=${pid}&category=laboratory&date=ge${since}&_count=200`),
    searchAll(s, `Condition?patient=${pid}&clinical-status=active&_count=100`, 2).catch(() => []),
    searchAll(s, `MedicationAdministration?patient=${pid}&_count=100`, 2).catch(() => []),
    s.encounter ? fhirGet(s, `Encounter/${encodeURIComponent(s.encounter)}`).catch(() => null) : Promise.resolve(null),
  ])
  const all = [patient, ...vitals, ...labs, ...conditions, ...meds, ...(encounter ? [encounter] : [])]
  return { resourceType: 'Bundle', type: 'collection', entry: all.map(resource => ({ resource })) }
}
