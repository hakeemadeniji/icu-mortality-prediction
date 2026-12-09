// Loads one synthetic, deteriorating ICU patient (ZZTEST) into the sandbox FHIR server and prints
// the URL an EHR would open to launch ICU-MP for that patient. No dependencies (Node >= 22).
//
//   docker compose --profile sandbox up -d fhir smart-launcher
//   node deploy/tools/sandbox_seed.mjs                       # defaults below
//   node deploy/tools/sandbox_seed.mjs <fhir base> <launcher> <icu-mp>
//   node deploy/tools/smart_launch_check.mjs "<printed url>" launch.png
//
// Test data only: US Core-shaped vital signs and laboratory results for the last 6 hours, written
// with fixed ids so the script can be re-run to refresh the timestamps. Never point it at a
// server that holds real patients.

const [fhir = 'http://localhost:8080/fhir', launcher = 'http://localhost:8090', app = 'http://localhost:8054'] = process.argv.slice(2)

const PATIENT = 'icump-sbx-pt1', PRACTITIONER = 'icump-sbx-dr1', ENCOUNTER = 'icump-sbx-enc1'
const now = Date.now()
const at = hoursAgo => new Date(now - hoursAgo * 3600e3).toISOString().slice(0, 19) + 'Z'
const lerp = (a, b, f) => a + (b - a) * f
const cat = code => [{ coding: [{ system: 'http://terminology.hl7.org/CodeSystem/observation-category', code }] }]
const ref = { subject: { reference: `Patient/${PATIENT}` }, encounter: { reference: `Encounter/${ENCOUNTER}` } }

function obs(id, category, loinc, display, value, unit, hoursAgo) {
  return {
    resourceType: 'Observation', id, status: 'final', category: cat(category),
    code: { coding: [{ system: 'http://loinc.org', code: loinc, display }] }, ...ref,
    effectiveDateTime: at(hoursAgo),
    valueQuantity: { value: Math.round(value * 10) / 10, unit, system: 'http://unitsofmeasure.org', code: unit },
  }
}

// [LOINC, name, value 6 h ago, value now, UCUM unit]: a patient sliding into septic shock
const VITALS = [
  ['8867-4', 'Heart rate', 92, 128, '/min'], ['9279-1', 'Respiratory rate', 17, 28, '/min'],
  ['8480-6', 'Systolic blood pressure', 122, 86, 'mm[Hg]'], ['8462-4', 'Diastolic blood pressure', 72, 48, 'mm[Hg]'],
  ['59408-5', 'Oxygen saturation by pulse oximetry', 97, 90, '%'], ['8310-5', 'Body temperature', 37.3, 38.9, 'Cel'],
  ['9269-2', 'Glasgow coma score total', 15, 14, '{score}'],
]
const LABS = [  // [LOINC, name, value, unit, hours ago]
  ['2524-7', 'Lactate', 1.8, 'mmol/L', 5.5], ['2524-7', 'Lactate', 4.2, 'mmol/L', 0.5],
  ['2160-0', 'Creatinine', 1.9, 'mg/dL', 1], ['777-3', 'Platelets', 110, '10*3/uL', 1],
  ['1975-2', 'Bilirubin.total', 1.4, 'mg/dL', 1], ['6690-2', 'Leukocytes', 17.5, '10*3/uL', 1],
  ['3094-0', 'Urea nitrogen', 32, 'mg/dL', 1],
]

const resources = [
  { resourceType: 'Patient', id: PATIENT, name: [{ family: 'ZZTEST', given: ['Sandbox'] }], gender: 'male', birthDate: '1954-06-01',
    identifier: [{ system: 'urn:icu-mp:sandbox', value: 'SBX0001' }] },
  { resourceType: 'Practitioner', id: PRACTITIONER, name: [{ family: 'ZZTEST', given: ['Clinician'] }] },
  { resourceType: 'Encounter', id: ENCOUNTER, status: 'in-progress',
    class: { system: 'http://terminology.hl7.org/CodeSystem/v3-ActCode', code: 'IMP' },
    subject: { reference: `Patient/${PATIENT}` }, period: { start: at(30) } },
]
for (let h = 6; h >= 0; h--) {
  for (const [code, name, from, to, unit] of VITALS) {
    resources.push(obs(`icump-sbx-v-${code}-${h}`, 'vital-signs', code, name, lerp(from, to, (6 - h) / 6), unit, h + 0.1))
  }
}
LABS.forEach(([code, name, value, unit, h], i) => resources.push(obs(`icump-sbx-l-${code}-${i}`, 'laboratory', code, name, value, unit, h)))

const bundle = {
  resourceType: 'Bundle', type: 'transaction',
  entry: resources.map(r => ({ resource: r, request: { method: 'PUT', url: `${r.resourceType}/${r.id}` } })),
}
let res
try {
  // a freshly started FHIR server can take a minute or two over its first write
  res = await fetch(fhir, { method: 'POST', headers: { 'Content-Type': 'application/fhir+json' },
                            body: JSON.stringify(bundle), signal: AbortSignal.timeout(240_000) })
} catch (e) {
  console.error(`Could not reach the FHIR server at ${fhir}: ${e.cause?.code ?? e.name}. Is the sandbox up and warmed?`)
  process.exit(1)
}
if (!res.ok) {
  console.error(`The FHIR server answered ${res.status}: ${(await res.text()).slice(0, 400)}`)
  process.exit(1)
}
console.error(`Loaded ${resources.length} resources into ${fhir} (Patient/${PATIENT}).`)

// A FHIR server that has just started answers its first searches slowly. Run the app's searches
// once here so that the launch itself is not held up by the server warming its caches.
for (const q of [`Observation?patient=${PATIENT}&category=vital-signs&date=ge${at(24)}&_count=200`,
                 `Observation?patient=${PATIENT}&category=laboratory&date=ge${at(24)}&_count=200`,
                 `Condition?patient=${PATIENT}&clinical-status=active&_count=100`,
                 `MedicationAdministration?patient=${PATIENT}&_count=100`]) {
  await fetch(`${fhir}/${q}`, { signal: AbortSignal.timeout(240_000) }).then(r => r.arrayBuffer()).catch(() => {})
}

// The launcher encodes its simulated launch context in the "launch" parameter:
// [launch type (0 = provider EHR launch), patient, provider, encounter, skip login, skip authorization,
//  simulate EHR frame, scope, redirect URIs, client id, client secret, error to simulate, JWKS URL, JWKS,
//  client type (0 = public), PKCE (1 = required)]
const context = [0, PATIENT, PRACTITIONER, ENCOUNTER, 1, 1, 0, '', '', '', '', '', '', '', 0, 1]
const launch = Buffer.from(JSON.stringify(context)).toString('base64url')
console.log(`${app.replace(/\/$/, '')}/launch?iss=${encodeURIComponent(`${launcher.replace(/\/$/, '')}/v/r4/fhir`)}&launch=${launch}`)
