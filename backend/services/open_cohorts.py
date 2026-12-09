"""
Open-data cohort builders: raw PhysioNet ICU tables -> the adapter's cohort CSV contract.

Two open, de-identified, adult-ICU datasets (Open Data Commons ODbL 1.0, no credentialing) are supported:

  * eICU Collaborative Research Database Demo 2.0.1  (multi-centre US, 2014-2015)
  * MIMIC-IV Clinical Database Demo 2.2              (single centre, Boston; 100 patients)

Both are first reduced to one tidy "events" table  (stay, t, var, value)  with ``t`` in hours since ICU
admission, in canonical units, after plausibility filtering. ``assemble`` then reduces events to one row per
stay in the column contract of ``services.mimic_adapter`` (so training, validation and the adapter share one
definition of the features). Training/extraction only: needs pandas, which the service does not.

Two reduction views are provided, because they answer different questions:

  worst24     Owner-specified contract: the risk-relevant extreme of every variable over hours 0-24 of the
              ICU stay (what APACHE II / SAPS II and the MIMIC SQL use). Not what the service computes.
  landmark24  Mirrors services/icump.py + fhir/mapping.build_snapshot exactly, evaluated 24 h after ICU
              admission: vital signs and FiO2 = LATEST value in the preceding VITALS_STALE_HOURS (4 h); GCS and
              most labs = worst value in the preceding 24 h (PaO2 min, WBC max only, Na/K/Hct latest);
              ventilation / vasopressor flags = any evidence in the preceding 24 h (LANDMARK_RULES below).
              Only stays still in the ICU at 24 h, and with >= 3 of the 5 core vital signs current (the service
              shows no estimate otherwise), are included. Nothing after the landmark is used.

Leakage rules: outcome = in-hospital death (hospital discharge status / hospital_expire_flag); no variable
that encodes disposition, code status, comfort measures or discharge is used; every value used is time-stamped
inside the window; APACHE-derived columns (which are computed from the same window) are not used as inputs.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

import pandas as pd

WINDOW_H = 24.0
VITALS_STALE_H = 4.0     # settings.VITALS_STALE_HOURS default
MIN_CORE_VITALS = 3      # settings.ALERT_MIN_CURRENT_VITALS default

# Plausibility ranges in canonical units. Values outside are treated as missing (device/charting artefacts).
PLAUSIBLE: Dict[str, Tuple[float, float]] = {
    "heart_rate": (20, 300), "resp_rate": (4, 80), "sbp": (30, 300), "dbp": (10, 200), "map": (20, 250),
    "temperature": (30, 43), "spo2": (50, 100), "gcs": (3, 15),
    "wbc": (0.1, 500), "platelets": (1, 2000), "bilirubin": (0.1, 60), "creatinine": (0.1, 30),
    "bun": (1, 250), "sodium": (90, 190), "potassium": (1.5, 9), "bicarbonate": (3, 60),
    "hematocrit": (10, 70), "pao2": (20, 700), "paco2": (10, 150), "ph": (6.6, 7.8),
    "lactate": (0.2, 30), "fio2": (0.21, 1.0),
}
EVENT_COLS = ["stay", "t", "var", "value"]


def _events(stay, t, var: str, value) -> pd.DataFrame:
    df = pd.DataFrame({"stay": stay, "t": t, "var": var, "value": value})
    return df.dropna(subset=["stay", "t", "value"])


def clean_events(ev: pd.DataFrame) -> pd.DataFrame:
    """Normalise FiO2 (percent -> fraction), then drop implausible values and out-of-range times."""
    ev = ev.copy()
    is_fio2 = ev["var"] == "fio2"
    pct = is_fio2 & (ev["value"] > 1.0)
    ev.loc[pct, "value"] = ev.loc[pct, "value"] / 100.0
    keep = pd.Series(True, index=ev.index)
    for var, (lo, hi) in PLAUSIBLE.items():
        m = ev["var"] == var
        keep &= ~m | ev["value"].between(lo, hi)
    return ev[keep & (ev["t"] <= WINDOW_H + 1e-9)].reset_index(drop=True)


# ---------------------------------------------------------------------------
# eICU Collaborative Research Database Demo
# ---------------------------------------------------------------------------
EICU_LABS = {  # lab.labname -> (variable, scale)
    "WBC x 1000": ("wbc", 1.0), "platelets x 1000": ("platelets", 1.0), "total bilirubin": ("bilirubin", 1.0),
    "creatinine": ("creatinine", 1.0), "BUN": ("bun", 1.0), "sodium": ("sodium", 1.0),
    "potassium": ("potassium", 1.0), "bicarbonate": ("bicarbonate", 1.0), "Hct": ("hematocrit", 1.0),
    "paO2": ("pao2", 1.0), "paCO2": ("paco2", 1.0), "pH": ("ph", 1.0), "lactate": ("lactate", 1.0),
    "FiO2": ("fio2", 1.0),
}
EICU_PRESSORS = ("norepinephrine", "epinephrine", "phenylephrine", "vasopressin", "dopamine", "neosynephrine",
                 "levophed", "adrenalin")
# Settings charted only on an invasive ventilator (PEEP / pressure support also appear on CPAP / BiPAP, so they are
# not used).
EICU_VENT_LABELS = ("Vent Rate", "Tidal Volume (set)", "Mean Airway Pressure", "Peak Insp. Pressure", "Plateau Pressure")
EICU_ETHNICITY = {"Caucasian": "WHITE", "African American": "BLACK/AFRICAN AMERICAN", "Hispanic": "HISPANIC/LATINO",
                  "Asian": "ASIAN", "Native American": "OTHER", "Other/Unknown": "UNKNOWN"}


def _eicu_age(a) -> Optional[float]:
    s = str(a).strip()
    if s.startswith(">"):
        return 90.0
    try:
        return float(s)
    except ValueError:
        return None


def eicu_stays(patient: pd.DataFrame) -> Tuple[pd.DataFrame, Dict[str, int]]:
    """Adult first-ICU-stay-of-first-hospital-stay cohort with a known in-hospital outcome, plus exclusion counts."""
    p = patient.copy()
    ex: Dict[str, int] = {"all_unit_stays": len(p)}
    p = p[p["unitvisitnumber"] == 1]
    ex["after_first_icu_stay_of_hospital_stay"] = len(p)
    p["age_y"] = p["age"].map(_eicu_age)
    p = p[p["age_y"] >= 18]
    ex["after_adult_18plus"] = len(p)
    p = p.sort_values(["hospitaldischargeyear", "patienthealthsystemstayid"]).drop_duplicates("uniquepid")
    ex["after_first_hospital_stay_per_patient"] = len(p)
    p = p[p["hospitaldischargestatus"].isin(["Alive", "Expired"])]
    ex["after_known_hospital_outcome"] = len(p)
    out = pd.DataFrame({
        "stay": p["patientunitstayid"], "age": p["age_y"],
        "gender": p["gender"].map({"Male": "M", "Female": "F"}),
        "race": p["ethnicity"].map(EICU_ETHNICITY).fillna("UNKNOWN"),
        "mortality": (p["hospitaldischargestatus"] == "Expired").astype(int),
        "los_h": p["unitdischargeoffset"] / 60.0, "site": p["hospitalid"],
    })
    return out.reset_index(drop=True), ex


def eicu_events(t: Dict[str, pd.DataFrame], stays: pd.DataFrame) -> pd.DataFrame:
    """Events from the raw eICU tables: vitalPeriodic, vitalAperiodic, nurseCharting, lab, infusiondrug,
    respiratoryCharting, treatment."""
    ids = set(stays["stay"])
    parts: List[pd.DataFrame] = []

    vp = t["vitalPeriodic"]
    vp = vp[vp["patientunitstayid"].isin(ids)]
    h = vp["observationoffset"] / 60.0
    for col, var in (("heartrate", "heart_rate"), ("respiration", "resp_rate"), ("sao2", "spo2"),
                     ("temperature", "temperature"), ("systemicsystolic", "sbp"),
                     ("systemicdiastolic", "dbp"), ("systemicmean", "map")):
        parts.append(_events(vp["patientunitstayid"], h, var, vp[col]))

    va = t["vitalAperiodic"]
    va = va[va["patientunitstayid"].isin(ids)]
    h = va["observationoffset"] / 60.0
    for col, var in (("noninvasivesystolic", "sbp"), ("noninvasivediastolic", "dbp"), ("noninvasivemean", "map")):
        parts.append(_events(va["patientunitstayid"], h, var, va[col]))

    nc = t["nurseCharting"]
    nc = nc[nc["patientunitstayid"].isin(ids)]
    h = nc["nursingchartoffset"] / 60.0
    tc = nc["nursingchartcelltypevalname"] == "Temperature (C)"
    parts.append(_events(nc.loc[tc, "patientunitstayid"], h[tc], "temperature",
                         pd.to_numeric(nc.loc[tc, "nursingchartvalue"], errors="coerce")))
    g = nc["nursingchartcelltypevalname"] == "GCS Total"
    # "Unable to score due to medication" is not a score: treated as missing, never as 3.
    parts.append(_events(nc.loc[g, "patientunitstayid"], h[g], "gcs",
                         pd.to_numeric(nc.loc[g, "nursingchartvalue"], errors="coerce")))

    lab = t["lab"]
    lab = lab[lab["patientunitstayid"].isin(ids) & lab["labname"].isin(EICU_LABS)]
    for name, (var, scale) in EICU_LABS.items():
        s = lab[lab["labname"] == name]
        parts.append(_events(s["patientunitstayid"], s["labresultoffset"] / 60.0, var, s["labresult"] * scale))

    inf = t["infusiondrug"]
    inf = inf[inf["patientunitstayid"].isin(ids)]
    nm = inf["drugname"].fillna("").str.lower()
    rate = pd.to_numeric(inf["drugrate"], errors="coerce").fillna(0)
    is_p = nm.map(lambda s: any(k in s for k in EICU_PRESSORS)) & (rate > 0)
    parts.append(_events(inf.loc[is_p, "patientunitstayid"], inf.loc[is_p, "infusionoffset"] / 60.0, "pressor", 1.0))

    rc = t["respiratoryCharting"]
    rc = rc[rc["patientunitstayid"].isin(ids) & rc["respchartvaluelabel"].isin(EICU_VENT_LABELS)]
    parts.append(_events(rc["patientunitstayid"], rc["respchartoffset"] / 60.0, "vent", 1.0))
    f = t["respiratoryCharting"]
    f = f[f["patientunitstayid"].isin(ids) & f["respchartvaluelabel"].isin(("FiO2", "FIO2 (%)"))]
    parts.append(_events(f["patientunitstayid"], f["respchartoffset"] / 60.0, "fio2",
                         pd.to_numeric(f["respchartvalue"], errors="coerce")))
    tr = t["treatment"]
    tr = tr[tr["patientunitstayid"].isin(ids)
            & tr["treatmentstring"].fillna("").str.contains("|mechanical ventilation", regex=False)
            & ~tr["treatmentstring"].fillna("").str.contains("non-invasive", case=False)]
    parts.append(_events(tr["patientunitstayid"], tr["treatmentoffset"] / 60.0, "vent", 1.0))
    return clean_events(pd.concat(parts, ignore_index=True))


def load_eicu_tables(directory: str) -> Dict[str, pd.DataFrame]:
    """Read the needed columns of the eICU demo ``*.csv.gz`` files from ``directory``."""
    cols = {
        "patient": ["patientunitstayid", "patienthealthsystemstayid", "uniquepid", "gender", "age", "ethnicity",
                    "hospitalid", "hospitaldischargeyear", "hospitaldischargestatus", "unitvisitnumber",
                    "unitdischargeoffset"],
        "vitalPeriodic": ["patientunitstayid", "observationoffset", "temperature", "sao2", "heartrate",
                          "respiration", "systemicsystolic", "systemicdiastolic", "systemicmean"],
        "vitalAperiodic": ["patientunitstayid", "observationoffset", "noninvasivesystolic",
                           "noninvasivediastolic", "noninvasivemean"],
        "nurseCharting": ["patientunitstayid", "nursingchartoffset", "nursingchartcelltypevalname",
                          "nursingchartvalue"],
        "lab": ["patientunitstayid", "labresultoffset", "labname", "labresult"],
        "infusiondrug": ["patientunitstayid", "infusionoffset", "drugname", "drugrate"],
        "respiratoryCharting": ["patientunitstayid", "respchartoffset", "respchartvaluelabel", "respchartvalue"],
        "treatment": ["patientunitstayid", "treatmentoffset", "treatmentstring"],
    }
    return {k: pd.read_csv(f"{directory}/{k}.csv.gz", usecols=v) for k, v in cols.items()}


def build_eicu(tables: Dict[str, pd.DataFrame], view: str) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    stays, exclusions = eicu_stays(tables["patient"])
    events = eicu_events(tables, stays)
    return assemble(stays, events, view, exclusions)


# ---------------------------------------------------------------------------
# MIMIC-IV Clinical Database Demo (raw hosp / icu tables)
# ---------------------------------------------------------------------------
MIMIC_CHART = {  # chartevents itemid -> (variable, offset converter)
    220045: "heart_rate", 220210: "resp_rate", 220277: "spo2",
    220050: "sbp", 220179: "sbp", 220051: "dbp", 220180: "dbp", 220052: "map", 220181: "map",
    223762: "temperature",                      # Celsius
    223761: "temperature_f",                    # Fahrenheit, converted below
    223835: "fio2",                             # Inspired O2 Fraction (percent or fraction)
    220739: "gcs_eye", 223900: "gcs_verbal", 223901: "gcs_motor",
}
MIMIC_LABS = {
    51301: "wbc", 51265: "platelets", 50885: "bilirubin", 50912: "creatinine", 51006: "bun", 50983: "sodium",
    50971: "potassium", 50882: "bicarbonate", 51221: "hematocrit", 50821: "pao2", 50818: "paco2", 50820: "ph",
    50813: "lactate", 50816: "fio2",
}
MIMIC_PRESSORS = (221906, 221289, 221749, 222315, 221662)
MIMIC_INVASIVE_VENT = 225792


def _mimic_race(r) -> str:
    return str(r or "UNKNOWN").upper()


def mimic_stays(icustays: pd.DataFrame, admissions: pd.DataFrame, patients: pd.DataFrame
                ) -> Tuple[pd.DataFrame, Dict[str, int]]:
    s = icustays.merge(admissions[["hadm_id", "race", "hospital_expire_flag"]], on="hadm_id", how="left") \
                .merge(patients[["subject_id", "gender", "anchor_age", "anchor_year"]], on="subject_id", how="left")
    ex: Dict[str, int] = {"all_unit_stays": len(s)}
    s["intime"] = pd.to_datetime(s["intime"])
    s["outtime"] = pd.to_datetime(s["outtime"])
    s["age_y"] = s["anchor_age"] + (s["intime"].dt.year - s["anchor_year"])
    s = s.sort_values(["subject_id", "intime"]).drop_duplicates("subject_id")
    ex["after_first_icu_stay_per_patient"] = len(s)
    s = s[s["age_y"] >= 18]
    ex["after_adult_18plus"] = len(s)
    s = s[s["hospital_expire_flag"].isin([0, 1])]
    ex["after_known_hospital_outcome"] = len(s)
    out = pd.DataFrame({
        "stay": s["stay_id"], "age": s["age_y"].clip(upper=90), "gender": s["gender"],
        "race": s["race"].map(_mimic_race), "mortality": s["hospital_expire_flag"].astype(int),
        "los_h": (s["outtime"] - s["intime"]).dt.total_seconds() / 3600.0, "site": 0,
        "intime": s["intime"], "hadm": s["hadm_id"],
    })
    return out.reset_index(drop=True), ex


def mimic_events(t: Dict[str, pd.DataFrame], stays: pd.DataFrame) -> pd.DataFrame:
    adm = stays.set_index("stay")["intime"]
    hadm = stays.set_index("stay")["hadm"]
    parts: List[pd.DataFrame] = []

    ce = t["chartevents"]
    ce = ce[ce["stay_id"].isin(adm.index) & ce["itemid"].isin(MIMIC_CHART)].copy()
    ce["t"] = (pd.to_datetime(ce["charttime"]) - ce["stay_id"].map(adm)).dt.total_seconds() / 3600.0
    ce["var"] = ce["itemid"].map(MIMIC_CHART)
    f = ce["var"] == "temperature_f"
    ce.loc[f, "valuenum"] = (ce.loc[f, "valuenum"] - 32) * 5 / 9
    ce.loc[f, "var"] = "temperature"
    gcs = ce[ce["var"].isin(["gcs_eye", "gcs_verbal", "gcs_motor"])]
    # GCS total = eye + verbal + motor charted together (verbal "No Response-ETT" is charted as 1, the minimum).
    tot = gcs.pivot_table(index=["stay_id", "t"], columns="var", values="valuenum", aggfunc="first").dropna()
    tot = tot.sum(axis=1).reset_index(name="value")
    parts.append(_events(tot["stay_id"], tot["t"], "gcs", tot["value"]))
    rest = ce[~ce["var"].isin(["gcs_eye", "gcs_verbal", "gcs_motor"])]
    for var, g in rest.groupby("var"):
        parts.append(_events(g["stay_id"], g["t"], var, g["valuenum"]))

    le = t["labevents"]
    le = le[le["itemid"].isin(MIMIC_LABS) & le["hadm_id"].isin(hadm.values)].copy()
    h2s = pd.Series(hadm.index, index=hadm.values)  # hadm_id -> stay (first stays only; one per patient)
    le["stay"] = le["hadm_id"].map(h2s)
    le = le[le["stay"].isin(adm.index)]
    le["t"] = (pd.to_datetime(le["charttime"]) - le["stay"].map(adm)).dt.total_seconds() / 3600.0
    for item, var in MIMIC_LABS.items():
        s = le[le["itemid"] == item]
        parts.append(_events(s["stay"], s["t"], var, s["valuenum"]))

    def hourly(df: pd.DataFrame, var: str) -> None:
        for r in df.itertuples():
            a = (pd.Timestamp(r.starttime) - adm[r.stay_id]).total_seconds() / 3600.0
            b = (pd.Timestamp(r.endtime) - adm[r.stay_id]).total_seconds() / 3600.0
            n = int(max(b - a, 0)) + 1
            parts.append(_events([r.stay_id] * n, [a + i for i in range(n)], var, 1.0))

    pe = t["procedureevents"]
    hourly(pe[pe["stay_id"].isin(adm.index) & (pe["itemid"] == MIMIC_INVASIVE_VENT)], "vent")
    ie = t["inputevents"]
    hourly(ie[ie["stay_id"].isin(adm.index) & ie["itemid"].isin(MIMIC_PRESSORS)], "pressor")
    return clean_events(pd.concat(parts, ignore_index=True))


def load_mimic_tables(directory: str) -> Dict[str, pd.DataFrame]:
    rd = lambda sub, name, cols=None: pd.read_csv(f"{directory}/{sub}/{name}.csv.gz", usecols=cols)  # noqa: E731
    return {
        "icustays": rd("icu", "icustays"), "admissions": rd("hosp", "admissions"),
        "patients": rd("hosp", "patients"),
        "chartevents": rd("icu", "chartevents", ["stay_id", "charttime", "itemid", "valuenum"]),
        "labevents": rd("hosp", "labevents", ["hadm_id", "charttime", "itemid", "valuenum"]),
        "procedureevents": rd("icu", "procedureevents", ["stay_id", "starttime", "endtime", "itemid"]),
        "inputevents": rd("icu", "inputevents", ["stay_id", "starttime", "endtime", "itemid"]),
    }


def build_mimic(tables: Dict[str, pd.DataFrame], view: str) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    stays, exclusions = mimic_stays(tables["icustays"], tables["admissions"], tables["patients"])
    events = mimic_events(tables, stays)
    return assemble(stays, events, view, exclusions)


# ---------------------------------------------------------------------------
# Reduction to one row per stay (the adapter's CSV contract)
# ---------------------------------------------------------------------------
# column -> (variable, reducer). Same extremes as scripts/sql/mimic/first_day_cohort.sql.
REDUCTIONS: List[Tuple[str, str, str]] = [
    ("heart_rate_max", "heart_rate", "max"), ("resp_rate_max", "resp_rate", "max"),
    ("sbp_min", "sbp", "min"), ("dbp_min", "dbp", "min"), ("mbp_min", "map", "min"),
    ("temperature_min", "temperature", "min"), ("temperature_max", "temperature", "max"),
    ("spo2_min", "spo2", "min"), ("gcs_min", "gcs", "min"),
    ("wbc_min", "wbc", "min"), ("wbc_max", "wbc", "max"), ("platelets_min", "platelets", "min"),
    ("bilirubin_max", "bilirubin", "max"), ("creatinine_max", "creatinine", "max"), ("bun_max", "bun", "max"),
    ("sodium_min", "sodium", "min"), ("sodium_max", "sodium", "max"),
    ("potassium_min", "potassium", "min"), ("potassium_max", "potassium", "max"),
    ("bicarbonate_min", "bicarbonate", "min"), ("hematocrit_min", "hematocrit", "min"),
    ("pco2_max", "paco2", "max"), ("ph_min", "ph", "min"), ("lactate_max", "lactate", "max"),
]
OUTPUT_COLUMNS = (["stay", "age", "gender", "race"] + [c for c, _, _ in REDUCTIONS]
                  + ["po2_min", "fio2_max", "vent_flag", "vasopressor_flag", "mortality"])


def worst_pf_pair(ev: pd.DataFrame) -> pd.DataFrame:
    """Per stay, the PaO2/FiO2 pair from ONE blood gas (same time stamp) with the lowest ratio.
    Pairing avoids the min-PaO2-with-max-FiO2 mismatch; stays with no paired gas get no P/F inputs."""
    a = ev[ev["var"] == "pao2"][["stay", "t", "value"]].rename(columns={"value": "po2_min"})
    b = ev[ev["var"] == "fio2"][["stay", "t", "value"]].rename(columns={"value": "fio2_max"})
    m = a.merge(b, on=["stay", "t"])
    if m.empty:
        return pd.DataFrame(columns=["stay", "po2_min", "fio2_max"])
    m["pf"] = m["po2_min"] / m["fio2_max"]
    return m.sort_values("pf").drop_duplicates("stay")[["stay", "po2_min", "fio2_max"]]


def _reduce(ev: pd.DataFrame, how: str) -> pd.DataFrame:
    return ev.groupby(["stay", "var"])["value"].agg(how).unstack("var")


# landmark24 reduction per variable, exactly as services/icump.py + fhir/mapping.build_snapshot do it:
#   "latest4h" = latest value within VITALS_STALE_HOURS before the landmark (terminology kind "vital"),
#   "min"/"max" = worst value in the 24 h before it (kind "lab"/"neuro"), "latest24h" = latest value in 24 h.
LANDMARK_RULES: Dict[str, str] = {
    "heart_rate": "latest4h", "resp_rate": "latest4h", "sbp": "latest4h", "dbp": "latest4h", "map": "latest4h",
    "temperature": "latest4h", "spo2": "latest4h", "fio2": "latest4h",
    "gcs": "min", "wbc": "max", "platelets": "min", "bilirubin": "max", "creatinine": "max", "bun": "max",
    "lactate": "max", "pao2": "min", "paco2": "max", "ph": "min", "bicarbonate": "min",
    "sodium": "latest24h", "potassium": "latest24h", "hematocrit": "latest24h",
}


def _landmark(ev: pd.DataFrame) -> pd.DataFrame:
    cols = {}
    for var, rule in LANDMARK_RULES.items():
        e = ev[ev["var"] == var]
        if rule == "latest4h":
            e = e[e["t"] > WINDOW_H - VITALS_STALE_H]
        if rule.startswith("latest"):
            cols[var] = e.sort_values("t", kind="stable").groupby("stay")["value"].last()
        else:
            cols[var] = e.groupby("stay")["value"].agg(rule)
    return pd.DataFrame(cols)


def assemble(stays: pd.DataFrame, events: pd.DataFrame, view: str, exclusions: Optional[Dict[str, int]] = None
             ) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """Reduce events to one row per stay in the adapter contract. ``view`` is 'worst24' or 'landmark24'."""
    if view not in ("worst24", "landmark24"):
        raise ValueError("view must be 'worst24' or 'landmark24'")
    ex = dict(exclusions or {})
    s = stays.copy()
    if view == "landmark24":
        s = s[s["los_h"] >= WINDOW_H]
        ex["after_still_in_icu_at_24h"] = len(s)
    ev = events[(events["t"] >= 0) & (events["t"] <= WINDOW_H) & events["stay"].isin(s["stay"])]
    measured = ev[~ev["var"].isin(["vent", "pressor"])]

    out = s.set_index("stay")[["age", "gender", "race"]].copy()
    if view == "landmark24":
        lm = _landmark(measured).reindex(out.index)
        for col, var, how in REDUCTIONS:
            # the service reads WBC as its 24 h maximum only, so there is no low-side column
            out[col] = float("nan") if col == "wbc_min" else lm[var]
        out["po2_min"], out["fio2_max"] = lm["pao2"], lm["fio2"]   # min PaO2 (24 h) with the current FiO2
    else:
        for col, var, how in REDUCTIONS:
            r = _reduce(measured[measured["var"] == var], how)
            out[col] = r[var] if var in r.columns else float("nan")
        pf = worst_pf_pair(measured).set_index("stay")
        out["po2_min"], out["fio2_max"] = pf["po2_min"], pf["fio2_max"]
    for flag, col in (("vent", "vent_flag"), ("pressor", "vasopressor_flag")):
        on = set(ev.loc[ev["var"] == flag, "stay"])
        out[col] = [1 if i in on else 0 for i in out.index]
    out["mortality"] = s.set_index("stay")["mortality"]
    out = out.reset_index()

    if view == "landmark24":
        # the service shows no estimate unless >= 3 of the 5 core vital signs are current
        core = [("heart_rate_max",), ("resp_rate_max",), ("sbp_min", "mbp_min"), ("spo2_min",), ("temperature_min",)]
        n_core = sum(out[list(c)].notna().any(axis=1).astype(int) for c in core)
        out = out[n_core >= MIN_CORE_VITALS]
        ex["after_at_least_3_core_vitals_current_at_24h"] = len(out)
    ex["final_stays"] = len(out)
    ex["final_deaths"] = int(out["mortality"].sum())
    return out[OUTPUT_COLUMNS].reset_index(drop=True), ex


def missingness(df: pd.DataFrame) -> Dict[str, float]:
    """Fraction missing per feature-relevant column."""
    cols = [c for c in df.columns if c not in ("stay", "gender", "race", "mortality", "vent_flag", "vasopressor_flag")]
    return {c: round(float(df[c].isna().mean()), 3) for c in cols}
