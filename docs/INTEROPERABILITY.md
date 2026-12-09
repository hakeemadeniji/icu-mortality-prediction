# ICU-MP 2.0 interoperability reference

This is for interface analysts and EHR integration engineers. Each section is one interface from
the catalogue on the [architecture page](architecture/index.html). The "In this release" column
there says which interfaces are built, which belong to the hospital and which are planned. The
code is the source of truth: [`backend/hl7v2/`](../backend/hl7v2), [`backend/fhir/`](../backend/fhir)
and [`backend/api/`](../backend/api).

## Standards and versions

| Area | Standard (version) |
|---|---|
| FHIR | R4 (4.0.1), US Core 6.1.0 profiles for reads |
| Authorization | SMART App Launch 2.2.0: EHR launch with PKCE (S256) for the app; Backend Services with `private_key_jwt` (RS384) for system access |
| Decision support | CDS Hooks 2.0.1, `patient-view` |
| Notifications | Subscriptions R5 Backport IG 1.1.0, R4 `Subscription`, `rest-hook`, `id-only` payload |
| Messaging | HL7 v2.5.1 / v2.6 over MLLP (optional TLS); IHE PCD-01 in; IHE ACM PCD-04 out |
| Codes | LOINC, IEEE 11073-10101 (MDC), UCUM, RxNorm, SNOMED CT, ICD-10-CM |

## IF-04: HL7 v2 in (MLLP or `POST /api/v1/hl7`)

| Message | Handling |
|---|---|
| `ADT^A01`, `A08` | Add or update the patient on the ICU census if `PV1-3.1` is one of `HL7_ICU_UNITS` |
| `ADT^A02` | Transfer: stays on the census if the new unit is an ICU, otherwise discharged from monitoring |
| `ADT^A03` | Discharge from monitoring |
| `ORU^R01` | Map each OBX, store it, rescore the patient. Ignored, with AA, for patients outside an ICU |
| other | `AR` "unsupported message type" |

**Fields read:**
- `MSH-9` and `MSH-10`;
- `PID-3.1` (MRN), `PID-5` (name), `PID-7` (birth date), `PID-8` (sex);
- `PV1-3` (unit^room^bed), `PV1-19` (visit number);
- `OBR-7`;
- `OBX-2/3/5/6/11/14`.

**OBX-11 result status:**
- `F`, `C` and `A` are used as final.
- `P` and `R` are used and counted as *unvalidated*. Device data arrives as `R` before the nurse validates it; it is shown in the data-quality section.
- `X`, `D` and `W` are excluded.

**Time:** `OBX-14` if present, otherwise `OBR-7`.

**Acknowledgements:**
- `AA` when handled;
- `AR` when the message cannot be accepted. An unparseable message, or one without `PID-3`, also goes to the review queue with its raw text.

## IF-05: FHIR Subscription in (`POST /api/v1/fhir/subscription`)

`GET /api/v1/fhir/subscription` returns the R4 backport `Subscription` for the EHR administrator to
create:
- criteria `Observation?category=vital-signs,laboratory`;
- channel `rest-hook` to this endpoint;
- payload `id-only`;
- header `Authorization: Bearer <SUBSCRIPTION_SECRET>`, compared in constant time.

`handshake` and `heartbeat` notifications are acknowledged. For an `event-notification`:
1. Each focus reference is read.
2. Its subject's last 24 h is fetched through IF-06.
3. The patient is rescored.

The fetch runs after the HTTP response, so the EHR is never kept waiting. A failed fetch goes to
the review queue.

## IF-06: FHIR reads (SMART Backend Services)

The service discovers the token endpoint from `{FHIR_BASE_URL}/.well-known/smart-configuration`.
It authenticates with an RS384-signed client assertion (`kid` = `FHIR_KEY_ID`), and serves the
public key at `/.well-known/jwks.json`. Tokens are cached until shortly before they expire.
Search results are followed through `next` links, up to 10 pages per search (a warning is logged if more
remain; vendors return the newest first). Requests time out after 30 s and are retried twice on 429, 502, 503, 504
and timeouts, honouring `Retry-After`. A failed read raises the server's own OperationOutcome text.

Per patient it reads:
- `Patient/{id}`;
- `Observation?patient&category=vital-signs|laboratory&date=ge{24h}`;
- `Condition?patient&clinical-status=active`;
- `MedicationAdministration?patient&effective-time=ge{24h}`.

**Observation handling:**
- Statuses `entered-in-error`, `cancelled`, `registered` and `unknown` are excluded.
- `preliminary` is used and counted as unvalidated.
- Blood-pressure panels (`85354-9`, `55284-4`) are split into their systolic and diastolic components.

**Snapshot rules:**
- Vitals: the latest value, if it is no older than `VITALS_STALE_HOURS` (4 h) as of now. Live evaluation
  (`/fhir/evaluate`, CDS Hooks, the SMART app) is always as of now, never as of the newest chart entry, and
  future-dated observations are ignored.
- Labs: the worst value within `LABS_WINDOW_HOURS` (24 h), for SOFA and APACHE II.
- Urine output: summed only when the observations cover at least 20 h of the day.

## IF-07: FHIR write-back (transaction Bundle)

| Resource | Content |
|---|---|
| `Observation` × computable scores | category `survey`; code from `https://icu-mp.org/fhir/CodeSystem/icu-mp-scores`; `valueQuantity` `{score}`; components with their points |
| `RiskAssessment` | `method` = model id and version; prediction 1 = in-hospital mortality, `probabilityDecimal` with `qualitativeRisk`; prediction 2 = the alert tier; `basis` = the source Observations; top drivers in `rationale` |
| `Flag` | Tier urgent or emergency only. Category `clinical`; code = the main reason (`icu-mp-alert-reason`); author `Device/icu-mp` |
| `Task` | Tier urgent or emergency only. `intent=proposal`, `priority` `stat` for emergency or `urgent`; focus = the RiskAssessment |
| `Provenance` | Targets every resource above. Agent `Device/icu-mp`, with the pipeline, scoring-engine and model versions; entities = source data |

Entries use `urn:uuid` full URLs, so references resolve inside the transaction. Values that came
in over HL7 v2 have no FHIR id, so they are not listed in `basis`. Write-back happens when the
tier, NEWS2 or mortality (by 2 points or more) changes, or hourly otherwise. It never happens
during the silent period.

## IF-08: CDS Hooks

- **Discovery:** `GET /cds-services` lists service `icu-mp-deterioration` on `patient-view`.
- **Prefetch:** patient, 24 h vital signs, 24 h labs, active conditions, medication administrations.
  If prefetch is absent, ICU-MP reads with the `fhirServer` and `fhirAuthorization` the EHR supplies.
- **Security:** every call must carry a JWT signed by an issuer listed in `CDS_TRUSTED_ISSUERS`
  (RS384 or ES384), with `aud` equal to the exact service URL. It is verified against that issuer's JWKS.
- **The card:**
  - indicator: `info` for no alert or watch, `warning` for urgent, `critical` for emergency;
  - summary of 140 characters or fewer;
  - detail with reasons, drivers and guideline actions;
  - source link to ICU-MP's governance page, which carries the model card;
  - `smart` link to the app.
- **Override reasons:** already aware, data error, goals of care, not clinically relevant.
- **Feedback:** `POST .../feedback` stores outcomes and override reasons for governance.
- **Silent period:** the hook still scores and audits, but returns `{"cards": []}`.

## IF-09: SMART app (EHR launch)

The launch URL is `/launch` and the redirect URI is `/app`. The app is a public client using PKCE
S256, with no client secret. It reads the same data as the CDS prefetch, using the clinician's own
token, and asks ICU-MP to evaluate it with `POST /api/v1/fhir/evaluate`. That call is stateless:
nothing is stored except an audit line. The app shows a preview of the write-back Bundle.
`GET /api/v1/smart/config` gives the client id and scopes. To embed the app in an EHR frame, list
the EHR origin in `FRAME_ANCESTORS`. The page's Content-Security-Policy sets `frame-ancestors`
from it.

Behaviour to expect:
- Every call to the EHR (discovery, token, each FHIR read) gives up after 30 seconds with a
  message telling the clinician to relaunch, so a slow EHR never leaves a spinner on screen.
- The app connects only to HTTPS EHRs. Plain HTTP on `localhost` is allowed only when
  `AUTH_MODE=dev`, for the local sandbox.
- If the EHR returns fewer than `ALERT_MIN_CURRENT_VITALS` current vital signs and no rule fires,
  the app shows "Not assessed" with the list of missing vital signs. It shows no mortality
  estimate and no write-back preview.

The launch has been run end to end in a real browser against two SMART launchers: the public
sandbox at `launch.smarthealthit.org` (a patient with no current data, which gives "Not
assessed"), and the local sandbox in `deploy/docker-compose.yml` (a synthetic deteriorating
patient, which gives an emergency assessment whose inputs each cite their source Observation).
`deploy/tools/smart_launch_check.mjs` repeats this check, and CI runs it on every pull request.
It has **not** been run against a vendor EHR (Epic, Oracle Health): that needs an app registered under a vendor developer
account. What can be checked without one has been: the FHIR read, mapping and evaluation path against Oracle Health's
open sandbox, and both vendors' discovery documents. See [VENDOR_EHR.md](VENDOR_EHR.md) for the results, the defects
found, per-vendor settings and the registration steps. At launch the app compares its scopes with the EHR's
`scopes_supported` and asks for the SMART v1 `.read` form of a resource scope when only that is listed (Oracle Health lists
Observation, Patient, Condition and Encounter that way).

## IF-10: Alarm (IHE ACM PCD-04, `ORU^R40`)

```
MSH|^~\&|ICU-MP|HOSPITAL|ACM|HOSPITAL|<ts>||ORU^R40^ORU_R40|<id>|P|2.6|||AL|NE||UNICODE UTF-8|||IHE_PCD_ACM_001^IHE PCD^1.3.6.1.4.1.19376.1.6.4.4.1^ISO
PID|||<MRN>^^^HOSPITAL^MR
PV1||I|<unit>^^<bed>
OBR|1|<alert id>^ICU-MP||196616^MDC_EVT_ALARM^MDC|||<ts>
OBX|1|ST|196616^MDC_EVT_ALARM^MDC|1.0.0.1|<reason>||||||F|||<ts>
OBX|2|ST|68481^MDC_ATTR_EVENT_PHASE^MDC|1.0.0.2|start||||||F
OBX|3|ST|68482^MDC_ATTR_ALARM_STATE^MDC|1.0.0.3|active||||||F
OBX|4|ST|68483^MDC_ATTR_ALARM_INACTIVATION_STATE^MDC|1.0.0.4|enabled||||||F
OBX|5|ST|0^ICU-MP_ALERT_TIER^99ICUMP|1.0.0.5|<tier>|||<PH|PM|PL>~SP|||F
OBX|6|ST|0^ICU-MP_ALERT_TEXT^99ICUMP|1.0.0.6|<summary>||||||F
OBX|7|ST|0^ICU-MP_ESCALATION_TARGET^99ICUMP|1.0.0.7|<target>||||||F
```

- **Priority (OBX-8):** emergency = PH, urgent = PM. `SP` marks the source as physiological.
- **Delivery:** to `ACM_MLLP_HOST:ACM_MLLP_PORT`, or as one file per message in `ACM_OUTBOUND_DIR`.
- **Durable outbox:** alarms go out before write-backs, and an alarm is retried until the ACM answers `AA` or `CA`.
- **Escalation:** an unacknowledged alert is re-sent to the next target (assigned nurse → charge nurse → rapid-response team) after `ALERT_ESCALATE_MINUTES`.
- **PCD-05 (alert status from the ACM):** planned. Until then, acknowledgement happens in ICU-MP: on the worklist, in the patient view, or at `POST /api/v1/alerts/{id}/acknowledge`.

## IF-11 and IF-12: outcomes and audit

- **Outcomes:** `POST /api/v1/governance/outcomes` accepts `[{"patient_key", "died", "source"}]`
  (scope `system/Observation.c`). The site's nightly Bulk Data `$export` job supplies it.
- **Audit:** every read, ingest, score, alert, acknowledgement and evaluation is appended to a
  SHA-256 hash chain.
  - `GET /api/v1/governance/audit/fhir` returns FHIR `AuditEvent`s, each carrying its chain hash.
  - `GET /api/v1/governance/audit/verify` recomputes the chain.
  - When `AUDIT_SYSLOG_HOST` is set, each entry is also sent to syslog.

## Code mappings

The source is [`backend/fhir/terminology.py`](../backend/fhir/terminology.py). Site-specific codes
go in `LOCAL_CODES`. Units are converted to the engine unit, for example °F → °C, µmol/L → mg/dL
for creatinine and bilirubin, kPa → mmHg, and FiO₂ % → fraction. A value whose unit cannot be
converted is rejected and reported, never guessed.

| Engine input | Unit | LOINC | IEEE 11073 MDC |
|---|---|---|---|
| heart_rate | /min | 8867-4 | 147842, MDC_ECG_HEART_RATE, MDC_PULS_OXIM_PULS_RATE, MDC_PULS_RATE |
| resp_rate | /min | 9279-1 | 151562, MDC_RESP_RATE, MDC_AWAY_RESP_RATE |
| sbp / dbp / map | mm[Hg] | 8480-6 / 8462-4 / 8478-0 | 150021 / 150022 / 150023; NONINV and ART variants |
| temperature | Cel | 8310-5, 8331-1 | MDC_TEMP_BODY, MDC_TEMP_CORE, MDC_TEMP_BLD |
| spo2 | % | 59408-5, 2708-6 | 150456, MDC_PULS_OXIM_SAT_O2 |
| fio2 | 1 | 3150-0 | MDC_VENT_CONC_AWAY_O2_INSP, MDC_CONC_AWAY_O2_INSP |
| o2_flow | L/min | 3151-8 | |
| gcs | {score} | 9269-2 | |
| wbc | 10*3/uL | 6690-2, 26464-8 | |
| platelets | 10*3/uL | 777-3, 26515-7 | |
| bilirubin | mg/dL | 1975-2 | |
| creatinine | mg/dL | 2160-0, 14682-9 | |
| bun | mg/dL | 3094-0, 6299-2 | |
| lactate | mmol/L | 2524-7, 32693-4 | |
| pao2 / paco2 | mm[Hg] | 2703-7 / 2019-8 | |
| arterial_ph | [pH] | 2744-1 | |
| sodium / potassium | mmol/L | 2951-2, 2947-0 / 2823-3, 6298-4 | |
| bicarbonate | mmol/L | 1963-8, 1960-4 | |
| hematocrit | % | 4544-3, 20570-8 | |
| urine_output_ml | mL | 9187-6 | |

| Flag | Source codes |
|---|---|
| Vasopressors and inotropes | RxNorm 7512 norepinephrine, 3992 epinephrine, 11149 vasopressin, 3628 dopamine, 8163 phenylephrine, 3616 dobutamine (SOFA counts dobutamine) |
| Mechanical ventilation | SNOMED CT 40617009, 243147009; device data MDC_VENT_MODE, MDC_VENT_RESP_RATE, MDC_VENT_VOL_TIDAL |
| Metastatic cancer | ICD-10-CM C77–C80 |
| Haematological malignancy | ICD-10-CM C81–C96 |
| AIDS | ICD-10-CM B20 |
| Severe organ insufficiency or immunocompromise | ICD-10-CM K72, K74.6, N18.6, I50.84, D84, Z94 |
