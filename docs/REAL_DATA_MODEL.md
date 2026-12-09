# Mortality model trained on open real ICU data

Status: **research and demonstration.** Model `2.1.0` replaces the synthetic-trained `2.0.0-demo`
as the bundled model. It is trained on a small open demonstration dataset. It is **not clinically
validated, not validated at any site, not prospectively validated, and not a cleared or approved
medical device.** Nothing here changes that. The numbers below come from
[`MODEL_CARD.md`](MODEL_CARD.md), which `backend/train_model.py` generates; where this page and
the card differ, the card wins.

## 1. Data

Both datasets are open access on PhysioNet: anyone may download them without an account or
agreement, under the Open Data Commons Open Database License (ODbL) v1.0. No credentialed data
was used or sought. The licence text is stored with the data (SHA-256
`bcdfcd4f31c790e30fb645dc36414907172405897adff329ad379eed85d12017`).

| | eICU Collaborative Research Database Demo | MIMIC-IV Clinical Database Demo |
|---|---|---|
| Version | 2.0.1 | 2.2 |
| Page | https://physionet.org/content/eicu-crd-demo/2.0.1/ | https://physionet.org/content/mimic-iv-demo/2.2/ |
| DOI | 10.13026/4mxk-na84 | 10.13026/dp1f-ex47 |
| Files | `https://physionet.org/files/eicu-crd-demo/2.0.1/<file>.csv.gz` | `https://physionet.org/files/mimic-iv-demo/2.2/{hosp,icu}/<file>.csv.gz` |
| What it is | 2,520 unit stays, 20 larger US hospitals, 2014 to 2015 | 100 patients, 140 ICU stays, one Boston hospital (dates shifted) |
| Role here | training and internal cross-validation | external validation only (too small to train on) |
| Stored at | `data/raw/eicu-crd-demo-2.0.1/files/` | `data/raw/mimic-iv-demo-2.2/files/` |

`data/raw/` and `data/processed/*.csv` are git-ignored. Nothing derived row-by-row from patients
is committed. The only derived file in the repository is the aggregate
[`results/tables/open_cohort_summary.json`](../results/tables/open_cohort_summary.json).

I did not use the PhysioNet zip downloads (the zip is generated on request and was very slow); each
needed file was downloaded individually and every file's SHA-256 was checked against the
`SHA256SUMS.txt` that PhysioNet publishes next to the data (all matched). Files read:

eICU (`SHA256SUMS.txt` values):

| File | SHA-256 |
|---|---|
| patient | `15e1eb52169828e3cfff3b67132a087298de4d0365bbb31bb294f6043bffd474` |
| lab | `e06852850abeb65211bc22ac43f17121ba41b14656fac862396449af84d8273a` |
| vitalPeriodic | `04dc093a2e77cd4c52ac7f2a47a8356fbb7456c7f15deb20d5abb1ca4303231d` |
| vitalAperiodic | `c294f46647990cb648b3ebfa589e83f330bdc0c2c922b5e8f23aa0ef99954635` |
| nurseCharting | `475000d63d4ef883b2e891d7197997201300bedc13fcf23e67add1abee11dafe` |
| infusiondrug | `3b9f024d28682884a820763ac516ae68b247ebf17903fee4f38240c04886d527` |
| respiratoryCharting | `21bfe647fea0a229d09ff04c775ec4270d20ae084131a987943da836df534235` |
| treatment | `daefee030fa1ad29593dce880ad86bdfbdbb1e33fcb3e78fa21d71cb01a08628` |

MIMIC-IV demo (`SHA256SUMS.txt` values; the whole 35-file archive was also checked, and the archive
`mimic-iv-demo-2.2.zip` itself is `97301a03820e8f41af211cf3462ddc19aefe75bbed05f11753859affaafeb8ec`):

| File | SHA-256 |
|---|---|
| hosp/admissions | `910b9f160ffdf1e08ea673585393f347c773ccc87d66875c627584a903ae8493` |
| hosp/patients | `59dcc6cd8450ddf03ad32cc7d76e41caa4c9633541715987f590c74835cf6fae` |
| hosp/labevents | `d51a4cf1ea63245abe7d544b0d50a928e9ee2ec5eb9a5ce85500aed0bd6c6dfc` |
| icu/icustays | `e05e81aa52a3022e522b6832a898101a69b84e64c17bb344d819e458d5bc21b3` |
| icu/chartevents | `90f096ad3db847ed1aaec073f8d86053c51fea7b616d3b046410e030f083d560` |
| icu/inputevents | `69597dca47e554e16645ca505167e9f39b07c1724e915ba54ccfb40f5fa0078a` |
| icu/procedureevents | `37454f286dc1eee6cef666b4fdf91452eb8bea6bfc3cf98d4ad179ebb4a741fa` |

### Attribution and licence notes

Contains information from the eICU Collaborative Research Database Demo and the MIMIC-IV Clinical
Database Demo, which are made available under the ODbL v1.0 (https://opendatacommons.org/licenses/odbl/1-0/).
The ODbL requires attribution and a licence notice, and share-alike for *derivative databases* that
are publicly used. This repository does not publish any derived database. The model coefficients and
the aggregate tables are produced works. (This is an engineering reading, not legal advice.)

- Pollard TJ, Johnson AEW, Raffa JD, Celi LA, Mark RG, Badawi O. The eICU Collaborative Research
  Database, a freely available multi-center database for critical care research. *Scientific Data*
  2018;5:180178.
- Johnson A, Pollard T, Badawi O, Raffa J. eICU Collaborative Research Database Demo (version 2.0.1).
  PhysioNet. 2021. https://doi.org/10.13026/4mxk-na84
- Johnson A, Bulgarelli L, Pollard T, Horng S, Celi LA, Mark R. MIMIC-IV Clinical Database Demo
  (version 2.2). PhysioNet. 2023. https://doi.org/10.13026/dp1f-ex47
- Johnson AEW et al. MIMIC-IV, a freely available electronic health record dataset. *Scientific
  Data* 2023;10:1.
- Goldberger A et al. PhysioBank, PhysioToolkit, and PhysioNet. *Circulation* 2000;101(23):e215-e220.

I did not search beyond these two. They are the open datasets that fit the existing feature contract;
to my knowledge (not re-checked here) the larger sets (full MIMIC-IV, full eICU, AmsterdamUMCdb, HiRID) need a
credentialed data-use agreement, which was out of bounds.

## 2. Cohort extraction

Code: [`backend/services/open_cohorts.py`](../backend/services/open_cohorts.py) (tests with
hand-made fixtures in `backend/tests/test_open_cohorts.py`) and the command-line wrapper
[`backend/build_open_cohorts.py`](../backend/build_open_cohorts.py). The output uses the column
contract of `services/mimic_adapter.py`, which I extended in two places: a `vasopressor_flag`
column and a `wbc_min` column (white-cell count is abnormal in both directions; the original SQL only
carried the maximum).

```bash
cd backend
venv/Scripts/python.exe build_open_cohorts.py \
    --eicu  ../data/raw/eicu-crd-demo-2.0.1/files --mimic ../data/raw/mimic-iv-demo-2.2/files \
    --out ../data/processed --summary ../results/tables/open_cohort_summary.json
venv/Scripts/python.exe train_model.py \
    --cohort-csv ../data/processed/eicu_landmark24.csv --external-csv ../data/processed/mimic_landmark24.csv \
    --cohort-summary ../results/tables/open_cohort_summary.json --version 2.1.0
```

Inclusion: first ICU stay of the hospital stay; adult (18 and over; eICU ">89" is coded 90); first
hospital stay per patient (eICU `uniquepid`); a known hospital discharge status. Outcome:
in-hospital death (`hospitaldischargestatus` / `hospital_expire_flag`).

Units and cleaning: temperature in degrees C (Fahrenheit rows are converted for MIMIC and ignored for
eICU where a Celsius row exists); FiO2 as a fraction (values above 1 are percentages); creatinine,
bilirubin and urea nitrogen in mg/dL; lactate mmol/L; PaO2/PaCO2 mmHg. Values outside physiological
plausibility ranges (`PLAUSIBLE` in the module, for example heart rate 20 to 300, SpO2 50 to 100) are
treated as missing. GCS "unable to score due to medication" is treated as missing, not as 3; in MIMIC a
verbal response of "No Response-ETT" is charted as 1. Ventilation is invasive only (eICU: settings
charted only on a ventilator, or a "mechanical ventilation" treatment; MIMIC: procedure 225792);
PEEP and pressure support alone are not counted because they also appear on CPAP and BiPAP.
Vasopressors: norepinephrine, epinephrine, phenylephrine, vasopressin, dopamine at a non-zero rate.
The PaO2/FiO2 pair for the worst-24h view comes from one blood gas (same time stamp), with the lowest
ratio, so the minimum PaO2 is not paired with an unrelated maximum FiO2.

### Two views, and why

The brief asked for first-24-hour physiology reduced to the worst value. The service does **not**
compute that. `fhir/mapping.build_snapshot` and `services/icump.py` use the **latest** vital sign
(within 4 h), the worst lab value in 24 h, GCS as a 24 h minimum, FiO2 as a current value, WBC as a
24 h maximum only, and organ-support flags from the last 24 h. A model trained on worst-24h vitals
would be scored on current vitals: a different feature definition. So there are two views:

| View | Definition | Use |
|---|---|---|
| `worst24` | Extreme per variable over hours 0 to 24 (APACHE/SAPS convention; matches `scripts/sql/mimic/first_day_cohort.sql`) | Sensitivity analysis only. Not eligible for shipping |
| `landmark24` | The service's own reductions, evaluated at 24 h after ICU admission. Only stays still in the ICU at 24 h and with at least 3 of the 5 core vital signs current (the service shows no estimate otherwise) | Training, internal evaluation, shipped model |

Parity is a test, not an assertion: `test_landmark_features_equal_the_services_snapshot_for_the_same_data`
feeds the same time-stamped values through `open_cohorts.assemble` and through the service's
`mapping.build_snapshot` and requires identical model feature vectors. The one known difference is
cosmetic: an absent vasopressor or ventilation flag is *missing* (contributes 0) in the service and
`False` (contributes 0) in training.

Leakage controls: only values time-stamped from 0 to 24 h are used (tests include rows at 25 h that
must be ignored); nothing about disposition, code status, comfort measures, discharge or length of
stay is a feature; APACHE-derived columns, which summarise the same window, are not inputs. The
landmark view conditions on being in the ICU at 24 h, so the model is only evidenced for that situation.

### Cohort sizes (eICU Demo)

| Step | `worst24` | `landmark24` |
|---|---:|---:|
| Unit stays | 2,520 | 2,520 |
| First ICU stay of the hospital stay | 2,119 | 2,119 |
| Adults | 2,111 | 2,111 |
| First hospital stay per patient | 1,793 | 1,793 |
| Known hospital outcome | 1,770 | 1,770 |
| Still in the ICU at 24 h | n/a | 1,187 |
| At least 3 of 5 core vital signs current at 24 h | n/a | 1,123 |
| **Final stays / deaths** | **1,770 / 163 (9.2 %)** | **1,123 / 113 (10.1 %)** |

External validation, MIMIC-IV demo: 140 stays, 100 first stays of adults with a known outcome (`worst24`:
100 stays, 11 deaths); `landmark24`: 85 stays, 7 deaths.

### Missingness and its handling

Missing means "not charted in the window". At training and at inference a missing input contributes
0 to the log-odds (treated as normal) and is listed with every prediction. Share missing in the
shipped training cohort (`landmark24`): age 0 %, heart rate 0 %, MAP 1 %, SpO2 4 %, respiratory rate
9 %, creatinine 9 %, urea nitrogen 9 %, WBC 13 %, platelets 14 %, ventilation and vasopressor flags
0 % (a flag is 0 when there is no evidence), temperature 29 %, GCS 36 %, bilirubin 56 %, arterial
pH 67 %, lactate 76 %, PaO2/FiO2 87 %. The full table is in the model card. Because arterial gases,
lactate and bilirubin are ordered mainly for sicker patients, missingness is itself informative,
and the model partly learns whether a test was ordered. That also means the model is sensitive to how
a site orders tests.

## 3. Training and evaluation

Existing flow (`train_model.py`), extended: with `--cohort-csv`, a 60/20/20 split is replaced by
**10 x repeated stratified 5-fold cross-validation with the L2 penalty chosen by inner 3-fold CV inside every
training fold** (nested), because a single 20 % test split of 1,123 stays holds about 23 deaths. Every
patient is scored only by models that never saw them. Intervals are percentile bootstrap intervals over
patients (400 resamples), so they include the variability of the cohort. The shipped coefficients are
refit on all 1,123 patients with the penalty chosen most often (L2 = 30).

Model size: all 17 features of the engine are kept. 113 events per 17 features is **6.6 events per
feature**, below the usual guidance of about 10, which is why the penalty is strong (L2 = 30). On
`worst24` the figure is 9.6. Dropping the four features with the most missingness (bilirubin, pH,
lactate, P/F) gave a lower out-of-fold AUROC in an exploratory run (0.821 against 0.831 on a first
cohort build) and removes lactate, which clinicians expect; the full set was kept.

### Results, eICU Demo, `landmark24` (n = 1,123, 113 deaths), out-of-fold, 95 % bootstrap CI

| | Real-data model 2.1.0 | Synthetic-trained model 2.0.0-demo, same patients |
|---|---:|---:|
| AUROC | 0.832 (0.799 to 0.867) | 0.809 (0.773 to 0.844) |
| Brier | 0.074 (0.063 to 0.086) | 0.105 (0.092 to 0.117) |
| Calibration intercept | 0.05 (-0.38 to 0.50) | -1.64 (-1.92 to -1.38) |
| Calibration slope | 1.03 (0.89 to 1.24) | 0.42 (0.30 to 0.56) |

Paired differences, real minus synthetic: AUROC +0.023 (-0.003 to +0.047); Brier -0.031
(-0.042 to -0.020). The synthetic-trained model never saw these patients, so the comparison is fair
to it. It over-predicts severely (mean predicted mortality 0.19 against 0.10 observed), has a slope of
0.42, and is much worse calibrated. **Discrimination is not shown to be better**: the AUROC gain is
within noise (the interval includes 0). It is shown to be no worse by more than the 0.02 margin.
SAPS II and APACHE II on the 722 stays where they are computable (no urine output or chronic-health
items in this extract): AUROC 0.809 and 0.804. Subgroup AUROCs and calibration tables are in the card;
subgroups have as few as 3 events, so they are not interpretable beyond "no gross failure".

Sensitivity analysis, `worst24` view (n = 1,770, 163 deaths; **not** the shipped definition):
AUROC 0.858 (0.827 to 0.885) against 0.818 (0.788 to 0.847) for the synthetic-trained model, paired
difference +0.040 (+0.018 to +0.065); slope 1.03 against 0.40.

### External validation, MIMIC-IV demo, `landmark24` (n = 85, 7 deaths)

| | Real-data model | Synthetic-trained model |
|---|---:|---:|
| AUROC | 0.896 (0.780 to 0.983) | 0.830 (0.655 to 0.970) |
| Brier | 0.078 (0.048 to 0.114) | 0.187 (0.127 to 0.248) |
| Calibration slope | 0.94 (0.48 to 2.19) | 0.24 (0.10 to 0.65) |
| Calibration intercept | -1.51 (-3.12 to -0.37) | -2.72 (-4.34 to -1.93) |
| Mean predicted / observed mortality | 0.199 / 0.082 | 0.350 / 0.082 |

With 7 deaths this establishes nothing about discrimination. It does show that the real-data model
**over-predicts mortality in the MIMIC demo (about 20 % predicted against 8 % observed)**, so its
calibration does not transport from the eICU demo to this single-centre sample (the intercept interval
excludes 0). The synthetic-trained model over-predicts more. This is the expected reason a site must
recalibrate locally before use.

## 4. Decision: promoted, with conditions

Rule (from the brief): promote only if, on real held-out data, discrimination is at least as good
and calibration is clearly not worse than the synthetic-trained model, and inference feature handling
matches training exactly.

| Criterion | Evidence | Result |
|---|---|---|
| Discrimination at least as good | AUROC +0.023 (-0.003 to +0.047); non-inferiority margin 0.02 is my judgement | Met (point estimate higher; not significantly higher) |
| Calibration clearly not worse | slope 1.03 vs 0.42, intercept 0.05 vs -1.64, Brier -0.031 (CI excludes 0) | Met, by a wide margin |
| Feature handling identical at inference | `landmark24` reductions are the service's; parity test | Met for the 17 model features, for the situation the model was trained in |
| Alert-tier impact understood | below | See below; thresholds not changed |

What was done: new version `2.1.0`, new sealed artifact in `backend/model_registry/icu-mp-mortality.json`
(its SHA-256 is printed in the model card; no file in the repository pinned the old one), the previous
artifact kept as `icu-mp-mortality-synthetic.json` as the comparison baseline.

**The service still refuses to run it in production mode.** The artifact is marked
`site_validated: false`; `main.py` refuses a non-`dev` start with such a model ("trained on public demo
data and has not been validated at this site"), exactly as it already refused the synthetic one. A site
that trains on its own data and passes local validation passes `--site-validated` to `train_model.py`
(an attestation by that site's governance, recorded in the artifact).

### Effect on alert tiers (clinical-safety analysis, measured on the 1,123 eICU landmark stays)

Thresholds are unchanged (`ALERT_MORTALITY_WATCH/URGENT/EMERGENCY` = 0.15 / 0.30 / 0.50), as are the
"Not assessed" gate and all rules. The thresholds are probability cut-offs, so they mean what they say
only for a calibrated model. For the real-data model, patients at or above 0.50 had an observed
mortality of 51 % (out-of-fold) and at or above 0.30 of 47 %; for the synthetic-trained model the same cuts
selected patients with an observed mortality of 34 % and 28 %. The thresholds are therefore *more*
appropriate for the new model than for the old one. The cost is fewer mortality-driven alerts:

| Policy on the same patients (rules plus mortality estimate) | pageable share (urgent + emergency) | pageable sensitivity | pageable PPV | emergency share | emergency sensitivity |
|---|---:|---:|---:|---:|---:|
| Rules only | 47.6 % | 73.5 % | 15.5 % | 13.6 % | 41.6 % |
| With synthetic-trained 2.0.0-demo | 52.0 % | 78.8 % | 15.2 % | 21.2 % | 60.2 % |
| With real-data 2.1.0 (out-of-fold) | 48.4 % | 77.0 % | 16.0 % | 15.0 % | 47.8 % |

Promotion lowers the share of patients escalated to emergency from 21 % to 15 %, and the share of deaths
(113) who were in the emergency tier from 60 % to 48 %. Roughly 2 percentage points of pageable sensitivity are
given up. The old model's extra sensitivity came from over-prediction, not from better ranking. The
owner or clinical safety officer should read this table before any use beyond demonstration; it is
a trade-off, not a free improvement. Also note how high the rules-only burden is on these real
patients: nearly half are pageable at 24 h. That is a property of the existing rules on this cohort
(charted values, not demonstration data) and is outside this change.

The seeded sandbox patient used by the CI SMART-launch check stays "Emergency" (NEWS2, hypotension, lactate and the sepsis
screen fire independently of the model), though its estimated mortality changes from 52 % to 37 %. The
demo census runs through the same tests unchanged.

## 5. Limits, plainly

- **Size.** 113 deaths for 17 features. Intervals are wide: AUROC +/- 0.035, calibration slope +/- 0.18. The
  external sample has 7 deaths.
- **Selection, era, country.** Demonstration subsets chosen by their publishers (eICU: 20 larger US hospitals,
  2014 to 2015; MIMIC: one Boston hospital). Not a random sample of ICU stays. Practice and populations have moved on.
- **Single time point.** Trained and tested at 24 h after admission, on patients still in the ICU. The service
  can score at any time. Earlier in the stay, with fewer labs, the model is extrapolating. About a third of
  adult first stays with a known outcome (1,770 to 1,187) leave the ICU before 24 h and are not represented.
- **Informative missingness** (section 2): behaviour depends on a site's ordering habits.
- **Calibration does not transport** (MIMIC demo above). Local recalibration is required.
- **No prospective, silent-mode, site or subgroup-adequate validation.** The subgroup tables have too few
  events to support fairness claims. Ethnicity was recoded from free text into coarse groups.
- **Comparators are partial.** SAPS II / APACHE II were computed on the stays where the extract supports them (no
  urine output, chronic-health or admission-type information), so they are a floor for those scores.
- **Not done.** Leave-one-hospital-out validation across the 20 eICU hospitals, multiple landmark times, a refit
  of the feature transforms on real data, and the APACHE IVa predictions the eICU database includes as a comparator.

Things in the existing code or docs that were wrong or surprising are listed in the change report: the
service-versus-contract mismatch above, and that a locally recalibrated artifact inherits the training
flags of its parent.
