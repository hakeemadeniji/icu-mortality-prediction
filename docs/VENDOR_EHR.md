# Vendor EHR compatibility: Epic and Oracle Health

For the hospital integration engineer and the project owner. It records what has and has not been
checked against Epic and Oracle Health (formerly Cerner), what was fixed, and how to finish the one
part that needs a vendor developer account.

**The authenticated SMART launch has not been run against any vendor EHR.** Nobody has registered ICU-MP with Epic
or Oracle Health, so no client ID exists. What follows is everything that can be checked without one.

## 1. What was checked, and against what (2026-12-09)

All requests were `GET` or CORS preflight `OPTIONS`, with a generic User-Agent and no credentials.
`python deploy/tools/vendor_compat_check.py` repeats all of it (section 6). Its last run exited 0:
45 checks passed, 4 warnings (the scope findings in 3.2), 0 failed.

| Endpoint | Result |
|---|---|
| Oracle Health **open** sandbox `https://fhir-open.cerner.com/r4/ec2458f2-1e24-41c8-b71b-0e701af7583d` | Reachable, **no authentication**, read-only. `/metadata`: FHIR 4.0.1. Observation search parameters `patient`, `category`, `date`, `_count`; Condition `clinical-status`; MedicationAdministration `effective-time`. `/.well-known/smart-configuration` is 404 here (no authorization on this host). |
| Oracle Health **secured** sandbox `https://fhir-ehr-code.cerner.com/r4/<same tenant>` | `/.well-known/smart-configuration` and `/metadata` are public. Observation search without a token is `401` `token-required`, as expected. Clinician ("provider") persona documented in section 3. |
| Epic sandbox `https://fhir.epic.com/interconnect-fhir-oauth/api/FHIR/R4` | `/metadata` (Epic "November 2026", US Core 6.1.0, FHIR 4.0.1) and `/.well-known/smart-configuration` are public. **Epic has no open data endpoint**: every data read needs a registered client ID. Epic's discovery is under the FHIR base, not at `/interconnect-fhir-oauth/.well-known/...` (404). |

### Data path, Oracle Health open sandbox (the only real vendor data reachable without an account)

ICU-MP's own `FhirClient.patient_context` queries (the same ones as `frontend/src/lib/smart.ts`),
then `fhir/mapping.py`, then the real `POST /api/v1/fhir/evaluate` (in process), for three fictional
test patients (ids 12742400, 12724065, 12724066), window 90 days:

| Patient | Read | Mapped | Result of the evaluation endpoint (as of now) | Replay as of the newest chart entry |
|---|---|---|---|---|
| 12742400 | 344 Observations, 824 Conditions | 380 | Not assessed (newest vitals 2026-11-19) | Emergency (HR 118, RR 30, SpO2 86 %, ABG, WBC mapped) |
| 12724065 | 46 Observations, 551 Conditions | 37 | Not assessed | No alert (BP, temperature, SpO2) |
| 12724066 | 182 Observations, 535 Conditions | 149, 17 excluded `entered-in-error` | Not assessed (1 of 5 core vitals current) | Not assessed (only BP) |

What this shows: the searches, paging through Oracle's `-pageContext` `next` links, the blood-pressure
panel `85354-9` split into components, proprietary-plus-LOINC code lists, UCUM units, `corrected` and
`entered-in-error` statuses, and the full scoring path all work on real vendor responses. The sandbox charts
are old, so a live evaluation is correctly "Not assessed"; the replay exists only to exercise scoring.
It is **not** a validation of the scores on vendor data.

Sandbox oddities seen, not ICU-MP faults: some patients have 500 to 800 "active" Conditions,
which sets the chronic-health flags (metastatic cancer, haematological malignancy) on test data;
there are Observations dated 2029 and 2099; a Condition search took 10 s once and returned a
504 after 55 s once.

## 2. Defects found and fixed

| # | Found on | Problem | Fix | Test |
|---|---|---|---|---|
| 1 | Oracle open sandbox (Observations dated 2029, 2099) | `snapshot_from_bundle` took the newest observation as "now". One future-dated entry moved "now" into the future and made every real vital sign stale. | `as_of` is never later than the clock; future-dated values are ignored (`backend/fhir/mapping.py`). | `test_future_dated_observation_does_not_make_current_vitals_stale` |
| 2 | Oracle open sandbox (old charts) | The live evaluation (`/api/v1/fhir/evaluate`, CDS Hooks, SMART app) was "as of the newest chart entry", so a three-week-old chart scored as an **Emergency**. Vitals older than `VITALS_STALE_HOURS` must not be current. | `evaluate_resources` is as of now unless an `as_of` is given (`backend/services/icump.py`). Behaviour change: a chart with no vital signs in the last 4 hours is now "Not assessed". | `test_live_evaluation_is_as_of_now_so_an_old_chart_is_not_assessed` |
| 3 | Oracle open sandbox (ReadTimeout at 15 s, a 504 after 55 s) | The FHIR client had a 15 s timeout, no retry, and error messages without the server's reason. One slow search failed the whole read. | 30 s timeout; two retries with backoff on 429/502/503/504 and on timeouts, honouring `Retry-After` (capped at 10 s); errors carry the OperationOutcome or gateway message; a warning is logged when paging stops at `max_pages` (vendors return newest first, so the oldest results are dropped). `backend/fhir/client.py` | `test_gateway_timeout_is_retried...`, `test_retry_after...`, `test_persistent_failure...`, `test_client_error_is_not_retried...`, `test_read_timeout...`, `test_paging_through_vendor_page_context_links_and_truncation_warning` |
| 4 | Oracle provider-persona discovery | The app requests `patient/Observation.rs` (and `Patient`, `Encounter`, `Condition` in the same form). Oracle's `scopes_supported` lists those resources only as `.read` and `.crus`. | The web app compares its scopes with `scopes_supported` and asks for the `.read` equivalent when only that is listed. It never widens to a scope that can write. EHRs that list no resource scopes (Epic) are untouched. `adaptScopes` in `frontend/src/lib/smart.ts` | `backend/tests/test_smart_scopes.py` (runs the TypeScript with Node; skipped if Node is absent) |
| 5 | Oracle sandbox | Oral temperature `8331-1` is sent beside `8310-5`; a site that sends only `8331-1` would lose temperature. | `8331-1` added to `LOINC_CODES`. Other site-specific temperature codes were not seen in the sandbox and were not added (add them to `LOCAL_CODES` in the terminology review). | `test_oral_temperature_loinc_alone_maps` |

Checked and found to need no change: blood-pressure panel components carry proprietary, LOINC and the
panel code together, and map; `valueQuantity.code` (UCUM) is used before `unit`, so `bpm`, `br/min`, `degC`,
`mmHg` and `x10^3/mcL` map correctly; `entered-in-error` is excluded and `corrected` is used; the `Accept:
application/fhir+json` header, `_count=200` (Oracle's documented maximum is 200), `date=ge<ISO instant>`
and `category=vital-signs|laboratory` are accepted; 404 returns an OperationOutcome.

**Known gaps, deliberately unchanged:**
- 7 of the 35 respiratory-rate observations in the sample arrive as `valueQuantity` `{unit: "minutes"}` with no UCUM code. They are rejected and
  listed under `unit_rejected` in the data-quality report; guessing breaths per minute is not safe.
- Potassium arrives in `g/dL` on most sandbox results (50 of 56 in the sample; rejected) and haemoglobin in several units (not used by the scores).
- `valueQuantity.comparator` (`<`, `>`) is ignored, as before; `dataAbsentReason` Observations are skipped because they have no value.
  None was seen in the sandbox sample, so neither was exercised against vendor data.

## 3. SMART client against the vendors' published documents

Sources: **O1** Oracle Health Authorization Framework, <https://docs.oracle.com/en/industries/health/millennium-platform-apis/authorization-framework>.
**O2** Oracle Observation search, <https://docs.oracle.com/en/industries/health/millennium-platform-apis/mfrap/op-observation-get.html>.
**O3** live discovery `https://fhir-ehr-code.cerner.com/r4/<tenant>/.well-known/smart-configuration`.
**E1** live `https://fhir.epic.com/interconnect-fhir-oauth/api/FHIR/R4/.well-known/smart-configuration`.
**E2** live Epic `/metadata`. Read on 2026-12-09.

### 3.1 Assumptions that hold

| ICU-MP assumes | Oracle Health | Epic |
|---|---|---|
| EHR launch | O3: `launch-ehr`. O1: the app "MUST include the scope of `launch`". | E1: `launch-ehr` |
| Public client | O3: `client-public` | E1: `client-public` |
| Authorization code + PKCE S256 | O3: `authorization_code`, `code_challenge_methods_supported: ["S256"]` | E1: `authorization_code`, `["S256"]` |
| `openid fhirUser` | O3 lists both. O1 describes both. | E1 lists both |
| Patient and encounter in the token response | O3 (provider persona): `context-ehr-patient`, `context-ehr-encounter`. O1: token response carries `patient` and `encounter`. | E1: `context-ehr-patient`, `context-ehr-encounter` |
| `aud` parameter | O1: requests without it are rejected automatically; the app sends it. | Not sourced |
| SMART v2 scopes | O1: Oracle implements SMART 2.0.0 STU2, and gives `patient/Observation.rs` as an example. O3: `permission-v2`. **But** see 3.2. | E1: `permission-v2`. `scopes_supported` lists no resource scopes, so the exact accepted strings cannot be checked without an account. |
| CORS for a browser client | Verified by preflight from a foreign origin, 2026-12-09: FHIR API, token endpoint and discovery answer `Access-Control-Allow-Origin: *`; the token endpoint allows `Content-Type, Authorization, Accept`. | Same, for FHIR API, token endpoint and discovery. |

CORS was verified on the **vendor sandboxes**. A hospital's own production host can be configured differently; check it
during site onboarding.

### 3.2 Assumptions that do not hold, or need care

1. **Oracle scopes (finding 4).** O3's `scopes_supported` for the clinician persona lists `patient/Observation.crus`,
   `.read`, `.write` (and the same for Patient, Condition, Encounter), but not `.rs`; only
   `patient/MedicationAdministration.rs` is listed in v2 form. O1 gives `.rs` as an example and says
   resource scope strings are in each API's page, which the Observation page (O2) does not list. Whether Oracle
   accepts `patient/Observation.rs` at authorization time cannot be seen without an app. The web app now
   asks for `.read` where only that is listed; if Oracle rejects it too, set `SMART_SCOPES` (3.3).
2. **Oracle: no wildcards, and registered scopes must be asked for one by one.** O1: "Wildcard scopes are currently not
   supported." The scopes you tick when registering are what the app may request.
3. **Oracle: short tokens.** O1: access tokens last 570 seconds. The app uses its token once, right after the launch, so it
   needs no refresh. It does not request `online_access`/`offline_access`, and nothing in ICU-MP stores a refresh token.
   A clinician who leaves the app open for more than 10 minutes and then re-evaluates will get an expired-token error and must relaunch.
4. **Oracle: redirect URI is matched strictly.** O1: "strict path validation, which includes trailing slashes", and
   must be an absolute URI. ICU-MP's is exactly `https://<icu-mp>/app` (no trailing slash). Register it character for character.
5. **Oracle: sign-in persona.** The clinician persona's authorize endpoint contains `/personas/provider/`; that is what an EHR
   launch from Millennium uses. The app discovers it from the `iss` it is launched with, so nothing to set.
6. **Epic: not verifiable.** Epic's documentation pages for OAuth, scopes, refresh tokens and token lifetime could not be
   read without a login (the OAuth page text fetched did not contain the relevant sections). **No claim is made about Epic's
   token lifetime, whether Epic issues refresh tokens to a public client, or which scope strings Epic accepts.** Epic's
   discovery document (E1) is the only Epic source used above.
7. **Both: the check tool cannot log in.** `smart_launch_check.mjs` stops at an interactive login page and prints it
   (its own header says so). For a vendor sandbox, complete the login in an ordinary browser, or use a vendor test
   configuration that skips it.

### 3.3 Per-vendor settings (`backend/icump.env`)

| Setting | Oracle Health | Epic |
|---|---|---|
| `SMART_CLIENT_ID` | the client ID Oracle issues | the non-production client ID Epic issues |
| `SMART_SCOPES` | Default works (the app adapts). If Oracle rejects it, register and set exactly `launch openid fhirUser patient/Patient.read patient/Encounter.read patient/Observation.read patient/Condition.read patient/MedicationAdministration.rs` | Default `launch openid fhirUser patient/Patient.rs patient/Encounter.rs patient/Observation.rs patient/Condition.rs patient/MedicationAdministration.rs`. If Epic wants v1 strings, the `.read` form of each. |
| `PUBLIC_BASE_URL`, `APP_BASE_URL` | the public HTTPS address of ICU-MP | the same |
| `FRAME_ANCESTORS` | the EHR origin, only if the EHR embeds the app in a frame | the same |
| `AUTH_MODE` | `dev` only for a local run of the check. It is off in production. | the same |

## 4. Registering the app (needs a developer account: not done)

The values to enter are the same for both vendors. They come from the code and `docs/DEPLOYMENT.md` section 3.

| Field | Value |
|---|---|
| Application type | SMART on FHIR app, **public** client (no secret), clinician-facing (provider/user persona, **not** patient) |
| FHIR version | R4 |
| Launch type | EHR launch (not standalone) |
| Launch URL | `https://<icu-mp>/launch` |
| Redirect URI | `https://<icu-mp>/app` |
| PKCE | S256 (the app always sends it) |
| Scopes | `launch openid fhirUser` plus read/search on Patient, Encounter, Observation, Condition, MedicationAdministration, patient-level |
| Write access | none from the app (the write-back preview is only displayed) |

Both vendors need an HTTPS redirect on a host you control; plain `http://localhost` will not do for a vendor
sandbox. A tunnel or a test host works. Oracle documents "explicit internet hosts or explicit URI activation schemes" (O1).

**Oracle Health.** Register at Oracle Health's developer program (the "Code Console"; the sign-up page was not opened here,
so the exact menu names are from memory and unverified). Register a SMART app on the provider persona, choose the scopes
in 3.3, enter the launch URL and redirect URI above, and use the tenant `ec2458f2-1e24-41c8-b71b-0e701af7583d` for the sandbox.
The issued client identifier is `SMART_CLIENT_ID`.
Oracle's sandbox launch is started from its test EHR/launch tooling, which produces `iss=https://fhir-ehr-code.cerner.com/r4/<tenant>` and `launch=<id>`.
For production, Oracle also describes a DNS TXT record `cerner-client-id=<id>` on the app's site (O1).

**Epic.** Register at `https://fhir.epic.com` ("Build Apps"; exact form labels unverified, the page needs a login). Choose a clinician-facing
application, a non-production client ID, R4, and tick the APIs matching the scopes above. Epic's sandbox publishes test
patients and test users on the same site. The launch URL and redirect URI are as above.

## 5. Running the existing launch check once a client ID exists

1. Put in `backend/icump.env` (or the container's environment): `SMART_CLIENT_ID=<issued id>`, `PUBLIC_BASE_URL` and
   `APP_BASE_URL` set to the HTTPS address of this ICU-MP, and `SMART_SCOPES` from 3.3 only if needed.
2. Start ICU-MP at that address (see `docs/DEPLOYMENT.md`).
3. Get the launch URL from the vendor's sandbox launch tool. It looks like
   `https://<icu-mp>/launch?iss=<vendor FHIR base>&launch=<id>`.
4. Run `node deploy/tools/smart_launch_check.mjs "<launch url>" launch.png` (Node 22, Chrome or Edge).
   Expect it to stop at the vendor's login page. Sign in once in a normal browser with the vendor's sandbox user and
   open the same URL there, or follow the vendor's way to skip login for test apps. The app should land on `/app` and show an
   assessment or "Not assessed" with the list of missing vital signs.
5. Things to look at if it fails: the redirect URI character for character, the scopes registered vs `GET /api/v1/smart/config`,
   `aud`, whether the token response includes `patient`, and the browser console for CORS errors.

What a successful vendor launch would still **not** show: scoring quality on that vendor's data, write-back (IF-07, a separate Backend Services
registration), CDS Hooks, or behaviour on a hospital's own configuration.

## 6. The compatibility tool

```bash
cd <repo> && backend/venv/Scripts/python deploy/tools/vendor_compat_check.py                 # Windows venv
python deploy/tools/vendor_compat_check.py --patients 12742400 --window-days 120 --max-pages 2
python deploy/tools/vendor_compat_check.py --skip-data                                      # discovery only
```

Needs the backend's Python environment, no account and no extra packages. Read-only, about eight requests per patient. Exit
code 1 if any check fails, including an unreachable sandbox, so it is **not** part of CI. `WARN` lines are findings.

## 7. Not verified, and why

- The authenticated SMART launch, token exchange, `patient`/`encounter` context in a real token response, and
  FHIR reads with a real bearer token: no client ID.
- Whether Oracle or Epic accept `patient/*.rs` or `.read` at authorization time (3.2).
- Any Epic data, Epic token lifetime, refresh tokens for public clients, and Epic scope strings.
- PKCE behaviour in Oracle's documentation: the Authorization Framework page text read did not mention PKCE for the
  code flow; the evidence is only the discovery document (O3). Oracle forum posts (search result titles only, not opened)
  suggest PKCE depends on registering the app as SMART v2, which is why section 4 asks for it.
- Vendor behaviour on lactate, GCS, FiO2, urine output and ventilator data: none of the sampled test patients had them.
- Any hospital's configuration, IF-05 subscriptions, IF-07 write-back, CDS Hooks with a vendor.
