# ICU-MP 2.0 regulatory position and plan

This is for the quality and regulatory lead, the clinical safety officer and the hospital's AI
governance committee. It records what ICU-MP is, how it is likely to be regulated, and which
pieces of evidence exist in this repository today versus which are still to be produced.
It is an engineering plan, not legal advice. Confirm the classification with the regulator,
for example through an FDA Q-Submission.

## Status today

ICU-MP 2.0 is research and decision-support software. **It is not a cleared or certified
medical device**, and it must not drive patient care until the steps below are complete. The
bundled model artifact (`2.1.0`) is trained on about 1,100 real adult ICU stays from the open eICU
Collaborative Research Database Demo (US, 2014 to 2015; 113 deaths), and only demonstrated on 85 stays
(7 deaths) of the open MIMIC-IV demo. That is a small, old, non-random subset, the estimates are
imprecise, and its calibration did not transport to the second dataset. It has no site, prospective or
silent-mode validation, so it supports no performance claim. The service refuses to load it in production
mode (`training.site_validated` is false), as it did the earlier synthetic-trained `2.0.0-demo`. Details,
data licences and limits: [REAL_DATA_MODEL.md](REAL_DATA_MODEL.md).

## Intended use (draft)

| | |
|---|---|
| Intended use | Decision support for qualified adult-ICU clinicians. It computes published early-warning and severity scores and a calibrated estimate of in-hospital mortality from routinely collected vital signs and laboratory results, to aid recognition of deterioration, sepsis and organ dysfunction. It alerts the care team when defined thresholds are met. |
| Users | Qualified clinicians (physicians, nurses, intensivists) and rapid-response teams |
| Population | Adults in intensive care |
| Not for | Autonomous diagnosis or treatment; paediatric, neonatal or non-ICU populations; use as a substitute for clinical judgement or local protocols |
| Output | Scores, a probability with its drivers, an alert tier and guideline-cited suggestions. The clinician decides; ICU-MP never orders. |

## Likely classification

- **United States.** FDA's clinical decision support guidance, revised in January 2026, keeps
  software that drives time-critical alerting or continuous patient monitoring inside device
  regulation. An ICU deterioration and mortality alert falls on that side of the line, even though
  every input and driver is shown to the clinician. The closest precedent is an AI sepsis-risk
  tool, which received a Class II De Novo authorization in April 2024 (DEN230036, 21 CFR
  880.6316). The expected route is **510(k) citing that classification, or a De Novo if no
  suitable predicate exists**, in either case as Class II software as a medical device.
- **European Union (if pursued).** Under MDR Annex VIII Rule 11, software that monitors vital
  physiological parameters where variations could result in immediate danger is class IIb.
  ICU-MP should plan for **class IIb** with notified-body review.

## Standards and how the design supports them

| Requirement | What exists in this repository | Still to do |
|---|---|---|
| **IEC 62304** software lifecycle | Modular architecture with clear units (`fhir/`, `hl7v2/`, `services/`, `api/`). More than 230 automated tests with a 90% coverage gate, run in CI on SQLite and PostgreSQL, plus an end-to-end SMART EHR launch test in a real browser. Exact dependency pins, which form the SOUP list. Versioned pipeline, scoring engine, guideline library and model. | Software development plan; requirements and architecture documents traced to tests; safety classification (plan for class B with external risk controls, C if analysis requires); formal problem resolution and configuration management records |
| **ISO 14971** risk management | Controls built in: missing inputs reported, never guessed; "not assessed" in place of "no alert" when too few vital signs are current; an open alert never resolved or downgraded by missing data; units that cannot be converted rejected; stale data excluded and flagged on the worklist; device data before nurse validation flagged; alarm hysteresis, suppression and escalation; durable alarm outbox; start-up refusal of unsafe configuration; silent mode | Hazard analysis (missed alert, false alert, wrong patient, stale data, alarm fatigue, downtime), risk-control verification, residual-risk evaluation, usability engineering (IEC 62366-1) |
| **ISO 13485** quality system | — | Quality management system at the manufacturer |
| **Cybersecurity, FD&C Act §524B; IEC 81001-5-1** | CycloneDX SBOMs for the service and web app built in CI. Dependency vulnerability gates (`pip-audit`, `npm audit`). OIDC and SMART scopes; verified CDS client JWTs; strict CSP; non-root, read-only container; hash-chained audit with FHIR AuditEvent and syslog export; ICU-MP sends PHI only to hospital systems (EHR, ACM), never outside the network | Threat model, penetration test, vulnerability disclosure policy, patch plan, security risk management report |
| **Clinical evaluation** | Validation harness: AUROC with bootstrap CI, Brier score, calibration, and subgroup gaps by sex, age and ethnicity. MIMIC-IV adapter. Model card generated by `train_model.py`. | Retrain on real data (MIMIC-IV, eICU or local); external validation at independent sites; prospective silent-mode study; human-factors validation |
| **Predetermined change control plan** (FDA final guidance, December 2024) | Sealed, SHA-256-pinned model artifacts. `recalibrate()` produces a new locked version without changing the features. A challenger model runs in shadow mode. Live drift and performance monitoring. | Write the PCCP: allowed modifications (local intercept and slope recalibration), the data and acceptance criteria for each, and the update and rollback protocol |
| **Transparency** | Model card; per-patient exact drivers; cited guideline actions; versions shown in the app and in every Provenance | HTI-5 (final October 2026, effective 28 December 2026) removes the certified-EHR source-attribute requirement, so ICU-MP publishes its own model card in the EHR |
| **Post-market surveillance** | Governance API and page: alert burden, time to acknowledge, missing inputs, drift (PSI), shadow comparison, performance on recorded outcomes | Complaint handling, MDR/vigilance reporting procedure (21 CFR 803), periodic safety update |

## Change control in practice

Any change to the scoring engine, the guideline library, the alert policy defaults or the model
is a controlled change:
1. Give it a new version.
2. Run the full test suite.
3. Record the model's SHA-256.
4. Validate in silent mode at the site.
5. Deploy only with governance sign-off.

The service records, in every assessment and every FHIR Provenance, the exact versions that
produced it. Any result can therefore be traced back to the software and model that produced it.
