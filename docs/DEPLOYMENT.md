# Deploying ICU-MP 2.0 at a hospital

This guide is for the hospital's integration analysts, infrastructure engineers and the clinical
informatics lead. It assumes the hospital has:
- an EHR with a US Core FHIR API and a SMART authorization server;
- an HL7 v2 interface engine (for example Rhapsody, Cloverleaf, Mirth or Iguana);
- an alarm communication manager (ACM);
- an OpenID Connect identity provider.

The interface IDs (IF-01 to IF-14) match the catalogue on the
[architecture page](architecture/index.html) and [INTEROPERABILITY.md](INTEROPERABILITY.md).

## 1. What gets installed

There is one container image, built from the repository `Dockerfile`. A single process serves:
- the API;
- the clinician web app, a static build served from the same origin;
- the CDS Hooks service;
- the FHIR Subscription receiver;
- an optional HL7 v2 MLLP listener.

State lives in PostgreSQL:
- patients on the ICU census;
- recent measurements (72 h by default, then pruned);
- assessments, alerts, the hash-chained audit log, the review queue and recorded outcomes.

| Resource | Pilot (one hospital) |
|---|---|
| ICU-MP container | 2 vCPU, 2 GB RAM; scoring takes milliseconds per patient |
| PostgreSQL 15+ | 2 vCPU, 4 GB RAM, 50 GB; back up with the hospital's standard policy |
| Network | Clinical network zone; reachable from the interface engine and EHR; TLS terminated by the hospital reverse proxy |

[`deploy/docker-compose.yml`](../deploy/docker-compose.yml) runs exactly this. Its optional
`sandbox` profile adds a stand-in EHR for integration testing: an open HAPI FHIR server, and
the SMART launcher in front of it acting as the EHR's authorization server (see section 7).
On Kubernetes, use the same image and settings with **one replica**. The audit chain is safe
across replicas because it uses a PostgreSQL advisory lock. However, the escalation sweep, the
outbox delivery worker and the write-back throttle run in each process, so a second replica would
double-send. Scale out only after those move to
leader election.

## 2. Configuration

All settings come from environment variables or `icump.env`. Start from
[`backend/icump.env.example`](../backend/icump.env.example), which documents every key.

When `AUTH_MODE=oidc`, the service **refuses to start** if any of the following is true:
- demo data is on;
- `SUBSCRIPTION_SECRET` is the default or shorter than 16 characters;
- no identity provider is configured;
- the model is not pinned by `MODEL_SHA256`;
- the loaded model was trained on synthetic data, or on public demo data and has not been validated at this site
  (`training.site_validated` false; the bundled models are both of these kinds).

These checks are deliberate. A misconfiguration fails loudly at start-up, not silently on a ward.

`ALERT_MIN_CURRENT_VITALS` (default 3) sets how many of the five core vital signs (heart rate,
respiratory rate, blood pressure, SpO2, temperature) must be current before ICU-MP will call a
patient "no alert". Below that, with no rule firing, the result is "Not assessed" and no mortality
estimate, CDS card or chart entry is produced. A vital sign is current for `VITALS_STALE_HOURS`.

Secrets are mounted read-only at `/run/secrets/icump/`:
- the RS384 private key for SMART Backend Services;
- the MLLP TLS certificate and key.

The validated model artifact is mounted at `/models/`. Never bake secrets or a site model into the image.

## 3. Identity and access

- **Clinician sign-in (IF-14).** Put the web app behind the hospital's OIDC-aware reverse proxy,
  for example oauth2-proxy or the proxy's own OIDC module. Configure it to pass the ID token as
  `Authorization: Bearer`. Set `OIDC_ISSUER` and `OIDC_AUDIENCE` to that client. ICU-MP verifies
  every token against the issuer's JWKS and reads SMART v2 scopes (`user/RiskAssessment.r` and so on).
- **Inside the EHR (IF-09).** Register a SMART app as a public client with PKCE:
  - Launch URL: `https://<icu-mp>/launch`
  - Redirect URI: `https://<icu-mp>/app`
  - Scopes: `launch openid fhirUser patient/Patient.rs patient/Encounter.rs patient/Observation.rs patient/Condition.rs patient/MedicationAdministration.rs`

  Put the issued client id in `SMART_CLIENT_ID`. Add the EHR origin to `FRAME_ANCESTORS` so the
  app can be embedded. The browser reads FHIR with the clinician's own token, which never leaves
  memory, and sends the ID token to ICU-MP.
- **System-to-system (IF-06, IF-07).** Register ICU-MP as a SMART Backend Services client. Give the
  EHR the JWKS URL `https://<icu-mp>/.well-known/jwks.json`, generated from `FHIR_PRIVATE_KEY_PATH`.
  Grant `system/*.rs` read on Patient, Encounter, Observation, Condition, MedicationAdministration
  and Procedure, and create on RiskAssessment, Observation, Flag, Task and Provenance only.
- **CDS Hooks (IF-08).** List each EHR as a trusted issuer in `CDS_TRUSTED_ISSUERS`, mapping its
  issuer to its JWKS URL. ICU-MP verifies the signed JWT on every hook call, with the audience set
  to the exact service URL.

## 4. Interfaces to build

1. **HL7 v2 copy route (IF-04).** In the interface engine, copy these messages from ICU units to
   ICU-MP over MLLP (port `HL7_MLLP_PORT`, TLS when `HL7_TLS_CERT` is set):
   - PCD-01 device ORU^R01;
   - LIS ORU^R01;
   - ADT^A01/A02/A03/A08.

   List the unit codes in `HL7_ICU_UNITS`. ICU-MP answers each message with an ACK:
   - AA for every message it handled, including ones it deliberately ignored, such as a non-ICU patient;
   - AR for messages it cannot accept. An unparseable message, or one with no usable patient
     identifier, also gets a review-queue entry holding the raw text.
2. **FHIR Subscription (IF-05).** Have the EHR administrator create the R4 backport Subscription
   returned by `GET /api/v1/fhir/subscription`, with the shared secret in the channel header. Use
   this route for nurse-validated results, and where the EHR offers no HL7 copy. Each notification
   triggers a read of the patient's last 24 h through IF-06, then a rescore.
3. **Write-back (IF-07).** Enable `FHIR_WRITE_BACK` only after testing in the EHR's test
   environment. ICU-MP writes when the result changes (tier, NEWS2, or mortality by 2 points or
   more) and otherwise hourly, so a minute-by-minute device feed does not flood the chart.
4. **Alarm route (IF-10).** Route ICU-MP's PCD-04 ORU^R40 messages to the ACM:
   - set `ACM_MLLP_HOST`/`ACM_MLLP_PORT`, or leave them empty to use the file drop in `ACM_OUTBOUND_DIR`;
   - agree escalation timers (`ALERT_ESCALATE_MINUTES`) and targets with nursing leadership;
   - until PCD-05 status intake is built, the nurse acknowledges in ICU-MP: on the worklist, in the patient view or via the EHR Task.
5. **Outcomes (IF-11).** Schedule the site's nightly Bulk Data `$export` of ICU discharges. Post
   outcomes to `POST /api/v1/governance/outcomes` (scope `system/Observation.c`). This feeds the
   live performance and calibration monitoring.
6. **Audit (IF-12).** Set `AUDIT_SYSLOG_HOST` to the site's log relay, which forwards over TLS to
   the SIEM. The same trail is available as FHIR AuditEvents at `GET /api/v1/governance/audit/fhir`.
   `GET /api/v1/governance/audit/verify` recomputes the hash chain.

## 5. Terminology review

Before going live, compare the site's codes with [`backend/fhir/terminology.py`](../backend/fhir/terminology.py):
- LOINC for labs and nursing observations;
- IEEE 11073 MDC for device data;
- RxNorm for vasopressors;
- SNOMED CT for ventilation;
- ICD-10-CM for the chronic conditions used by APACHE II and SAPS II.

Add local codes to `LOCAL_CODES`. Values in units that cannot be converted are rejected and listed
in each assessment's data-quality section, never guessed. Unmapped codes appear there too. Run a
week of real feed in the test environment and clear every unmapped code that matters.

## 6. Silent period, then go-live

1. Run with `ALERTS_VISIBLE=false` for at least four weeks. Every score is computed and recorded,
   but no alarm, CDS card or chart entry is produced. Restrict web-app access to the validation
   team in the identity provider.
2. Measure on local outcomes:
   - discrimination and calibration;
   - alert rate per patient-day;
   - time to acknowledge;
   - gaps between subgroups (sex, age, ethnicity).

   Use the governance page, and `backend/validate_scores.py` on an extract. Recalibrate the model
   if needed (`mortality_model.recalibrate`), then pin the new SHA-256.
3. Set the mortality thresholds (`ALERT_MORTALITY_*`) from the observed alert burden.
4. Run site acceptance tests:
   - latency;
   - a lost feed, stale data, a wrong-patient message, EHR downtime and ACM downtime.

   With a lost feed, expect the following. The worklist marks the patient "No new data since …".
   A patient with no alert changes to "Not assessed". An open alert stays open and keeps
   escalating: a result computed without current vital signs never resolves or downgrades it.

   Outbound messages wait in a durable outbox in the database, and alarms go out before
   write-backs. An alarm is retried with backoff until the ACM accepts it with AA or CA. A
   write-back is parked in the review queue after 12 failed attempts. Check that nothing is lost
   across a restart.
5. Get sign-off from the AI governance committee, publish the model card in the EHR, train staff,
   then set `ALERTS_VISIBLE=true`.

## 7. Running it

| What | Where |
|---|---|
| Liveness and versions | `GET /health` (also the container health check) |
| Metrics | `GET /metrics` (Prometheus): census, assessments, open alerts, review queue, outbox depth, deliveries and failures |
| Clinical governance | Web app → Governance: tier mix, missing inputs, drift (PSI), shadow model, performance on outcomes, audit chain, review queue |
| Interface errors | The review queue holds every message ICU-MP could not parse or fetch, with the raw text |

**Integration test with the sandbox EHR.** Before connecting to the hospital's EHR test
environment, run the SMART launch against the sandbox to prove the installation end to end:

```bash
docker compose --profile sandbox up -d fhir smart-launcher
node tools/sandbox_seed.mjs http://localhost:8080/fhir http://localhost:8090 http://localhost:8054
node tools/smart_launch_check.mjs "<the URL it prints>" launch.png
```

The first command starts the FHIR server and the launcher. The second loads a synthetic,
deteriorating patient and prints the launch URL. The third drives a headless browser through
launch, sign-in, token exchange, chart reads and evaluation, then reports every request and saves a
screenshot. It exits 0 only when the app shows a result. The same check works against the EHR
vendor's sandbox: pass it the launch URL that the EHR produces. Because the sandbox speaks plain
HTTP, ICU-MP must run with `AUTH_MODE=dev` for this test; in production the app connects only to
HTTPS EHRs. Move host ports with `FHIR_SANDBOX_PORT`, `SMART_LAUNCHER_PORT` and `ICUMP_HTTP_PORT`.

**Upgrades.** A new image or model is a controlled change: record its version and SHA-256, run
the test suite and a short silent period, then switch. **Downtime.** When ICU-MP is down,
clinicians use the hospital's standard early-warning process. The EHR and the ACM do not depend
on ICU-MP.
