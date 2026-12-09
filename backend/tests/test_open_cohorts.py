"""Open-data cohort builders on tiny hand-made tables (no real patient data), and training/inference parity."""

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from fhir import mapping
from services import mimic_adapter as ma
from services import model_eval as me
from services import mortality_model as mm
from services import open_cohorts as oc


def _df(rows, cols):
    return pd.DataFrame(rows, columns=cols)


def eicu_tables():
    pat_cols = ["patientunitstayid", "patienthealthsystemstayid", "uniquepid", "gender", "age", "ethnicity", "hospitalid",
                "hospitaldischargeyear", "hospitaldischargestatus", "unitvisitnumber", "unitdischargeoffset"]
    patient = _df([
        [1, 11, "a", "Male", "70", "Caucasian", 56, 2014, "Expired", 1, 3000],    # kept in both views
        [2, 12, "b", "Female", "> 89", "African American", 56, 2014, "Alive", 1, 3000],
        [3, 13, "c", "Male", "17", "Asian", 56, 2014, "Alive", 1, 3000],           # child
        [4, 14, "d", "Male", "60", "Other/Unknown", 56, 2014, "Alive", 2, 3000],   # not the first ICU visit
        [5, 15, "e", "Male", "50", "Hispanic", 56, 2015, "Alive", 1, 600],         # leaves before 24 h
        [6, 16, "a", "Male", "71", "Caucasian", 56, 2015, "Alive", 1, 3000],       # same patient, later hospital stay
        [7, 17, "g", "Male", "55", "Caucasian", 56, 2014, None, 1, 3000],          # unknown outcome
    ], pat_cols)
    vp_cols = ["patientunitstayid", "observationoffset", "heartrate", "sao2", "temperature", "respiration",
               "systemicsystolic", "systemicdiastolic", "systemicmean"]
    vp = _df([
        [1, 600, 150, 90, 38.0, 24, 101, 60, 70],
        [1, 1300, 90, 95, 37.0, 20, 120, 70, 85],
        [1, 1400, 110, 96, 36.5, 22, 130, 75, 90],      # the latest reading within the 4 h before the landmark
        [1, 1500, 200, 70, 41.0, 40, 50, 30, 40],       # after the 24 h window: must never be used
        [1, 1000, 0, 0, 36.0, 0, 0, 0, 0],              # zeros are charting artefacts, not physiology
        [2, 1400, 80, 99, 36.8, 16, 118, 70, 86],
        [5, 100, 85, 97, 36.9, 18, 119, 70, 86],
        [3, 100, 85, 97, 36.9, 18, 119, 70, 86],
        [6, 100, 85, 97, 36.9, 18, 119, 70, 86],
    ], vp_cols)
    va = _df([[1, 1390, 100, 55, 70], [1, 800, 140, 80, 100]],
             ["patientunitstayid", "observationoffset", "noninvasivesystolic", "noninvasivediastolic", "noninvasivemean"])
    nc = _df([
        [1, 1000, "GCS Total", "9"], [1, 1100, "GCS Total", "Unable to score due to medication"],
        [1, 1000, "Temperature (C)", "36.0"], [1, 900, "Temperature (F)", "96.8"], [2, 1000, "GCS Total", "15"],
    ], ["patientunitstayid", "nursingchartoffset", "nursingchartcelltypevalname", "nursingchartvalue"])
    lab = _df([
        [1, 100, "creatinine", 1.0], [1, 1000, "creatinine", 3.0], [1, 1500, "creatinine", 9.0],
        [1, 500, "paO2", 60.0], [1, 500, "FiO2", 80.0], [1, 900, "paO2", 90.0], [1, 900, "FiO2", 40.0],
        [1, 700, "total bilirubin", 2.5], [1, 700, "WBC x 1000", 2.0], [1, 800, "WBC x 1000", 15.0],
        [1, 300, "sodium", 150.0], [1, 1200, "sodium", 135.0], [1, 400, "pH", 6.0], [1, 450, "pH", 7.2],
        [1, 650, "lactate", 4.0], [2, 300, "lactate", 1.0],
    ], ["patientunitstayid", "labresultoffset", "labname", "labresult"])
    infusion = _df([[1, 1200, "Norepinephrine (mcg/min)", "5"], [1, 1300, "Norepinephrine (mcg/min)", "0"],
                    [2, 1200, "Heparin (units/hr)", "800"]],
                   ["patientunitstayid", "infusionoffset", "drugname", "drugrate"])
    resp = _df([[1, 700, "Vent Rate", "14"], [1, 1405, "FiO2", "35"], [2, 700, "PEEP", "5"], [2, 800, "FiO2", "30"]],
               ["patientunitstayid", "respchartoffset", "respchartvaluelabel", "respchartvalue"])
    treat = _df([[2, 100, "pulmonary|ventilation and oxygenation|non-invasive ventilation"],
                 [5, 100, "pulmonary|ventilation and oxygenation|mechanical ventilation"]],
                ["patientunitstayid", "treatmentoffset", "treatmentstring"])
    return {"patient": patient, "vitalPeriodic": vp, "vitalAperiodic": va, "nurseCharting": nc, "lab": lab,
            "infusiondrug": infusion, "respiratoryCharting": resp, "treatment": treat}


def test_eicu_cohort_exclusions_and_outcome():
    df, ex = oc.build_eicu(eicu_tables(), "worst24")
    assert ex["all_unit_stays"] == 7 and ex["after_first_icu_stay_of_hospital_stay"] == 6
    assert ex["after_adult_18plus"] == 5 and ex["after_first_hospital_stay_per_patient"] == 4
    assert ex["after_known_hospital_outcome"] == 3 and ex["final_stays"] == 3 and ex["final_deaths"] == 1
    assert sorted(df["stay"]) == [1, 2, 5]
    assert df.set_index("stay").loc[1, "mortality"] == 1
    assert df.set_index("stay").loc[2, "age"] == 90 and df.set_index("stay").loc[2, "race"] == "BLACK/AFRICAN AMERICAN"


def test_eicu_worst24_reduces_to_the_extreme_inside_the_window_only():
    r = oc.build_eicu(eicu_tables(), "worst24")[0].set_index("stay").loc[1]
    assert r["heart_rate_max"] == 150 and r["resp_rate_max"] == 24            # 200 / 40 at 25 h are excluded
    assert r["sbp_min"] == 100 and r["dbp_min"] == 55 and r["mbp_min"] == 70   # invasive and non-invasive pooled
    assert r["temperature_min"] == 36.0 and r["temperature_max"] == 38.0       # Fahrenheit rows are ignored
    assert r["spo2_min"] == 90 and r["gcs_min"] == 9                             # "unable to score" is not a score
    assert r["creatinine_max"] == 3.0                                            # 9.0 at 25 h excluded
    assert r["bilirubin_max"] == 2.5 and r["lactate_max"] == 4.0
    assert (r["wbc_min"], r["wbc_max"]) == (2.0, 15.0) and (r["sodium_min"], r["sodium_max"]) == (135.0, 150.0)
    assert r["ph_min"] == 7.2                                                    # pH 6.0 is implausible
    assert r["vent_flag"] == 1 and r["vasopressor_flag"] == 1                    # zero-rate infusion alone would not count


def test_pf_pair_comes_from_one_blood_gas_with_the_lowest_ratio():
    r = oc.build_eicu(eicu_tables(), "worst24")[0].set_index("stay").loc[1]
    assert r["po2_min"] == 60.0 and r["fio2_max"] == pytest.approx(0.8)         # 75, not 60 with the later 0.4 or 90 with 0.8


def test_flags_ignore_noninvasive_ventilation_and_peep_alone():
    df = oc.build_eicu(eicu_tables(), "worst24")[0].set_index("stay")
    assert df.loc[2, "vent_flag"] == 0 and df.loc[2, "vasopressor_flag"] == 0   # NIV, PEEP only, heparin
    assert df.loc[5, "vent_flag"] == 1                                           # invasive "mechanical ventilation" treatment


def test_eicu_landmark_uses_only_stays_in_icu_at_24h_and_the_service_reductions():
    df, ex = oc.build_eicu(eicu_tables(), "landmark24")
    assert ex["after_still_in_icu_at_24h"] == 2 and sorted(df["stay"]) == [1, 2]
    r = df.set_index("stay").loc[1]
    assert r["heart_rate_max"] == 110 and r["spo2_min"] == 96 and r["resp_rate_max"] == 22   # latest within 4 h
    assert r["sbp_min"] == 130 and r["dbp_min"] == 75 and r["mbp_min"] == 90   # latest reading (1400 min), not the minimum
    assert r["gcs_min"] == 9 and r["creatinine_max"] == 3.0 and r["wbc_max"] == 15.0
    assert np.isnan(r["wbc_min"])                          # the service reads WBC as its 24 h maximum only
    assert r["sodium_min"] == r["sodium_max"] == 135.0     # latest in 24 h
    assert r["po2_min"] == 60.0 and r["fio2_max"] == pytest.approx(0.35)   # min PaO2 with the CURRENT FiO2


def test_landmark_needs_three_current_core_vitals():
    t = eicu_tables()
    t["vitalPeriodic"] = t["vitalPeriodic"][t["vitalPeriodic"]["patientunitstayid"] != 2]
    df, ex = oc.build_eicu(t, "landmark24")
    assert list(df["stay"]) == [1] and ex["after_at_least_3_core_vitals_current_at_24h"] == 1


def test_view_is_validated():
    with pytest.raises(ValueError):
        oc.assemble(pd.DataFrame(), pd.DataFrame(), "bogus")


def test_fio2_percent_is_converted_and_implausible_values_dropped():
    ev = pd.DataFrame({"stay": [1] * 4, "t": [1.0, 2.0, 3.0, 30.0], "var": ["fio2", "fio2", "heart_rate", "heart_rate"],
                       "value": [40.0, 0.5, 400.0, 80.0]})
    c = oc.clean_events(ev)
    assert list(c["value"]) == [0.4, 0.5]          # HR 400 implausible; the 30 h row is outside the window


def mimic_tables():
    t0 = datetime(2150, 1, 1, 8, 0)
    icu = _df([[1, 100, 1000, t0, t0 + timedelta(hours=60)], [1, 100, 1001, t0 + timedelta(days=90), t0 + timedelta(days=91)],
               [2, 200, 2000, t0, t0 + timedelta(hours=10)]], ["subject_id", "hadm_id", "stay_id", "intime", "outtime"])
    adm = _df([[100, "WHITE", 1], [200, "ASIAN", 0]], ["hadm_id", "race", "hospital_expire_flag"])
    pts = _df([[1, "F", 60, 2150], [2, "M", 70, 2150]], ["subject_id", "gender", "anchor_age", "anchor_year"])
    h = lambda x: (t0 + timedelta(hours=x)).isoformat(sep=" ")   # noqa: E731
    ce = _df([
        [1000, h(1), 220045, 120.0], [1000, h(23.5), 220045, 95.0], [1000, h(25), 220045, 190.0],
        [1000, h(23.5), 223761, 100.4], [1000, h(2), 220739, 4.0], [1000, h(2), 223900, 1.0], [1000, h(2), 223901, 6.0],
        [1000, h(23), 220179, 90.0], [1000, h(23.5), 220277, 94.0], [1000, h(23.5), 220210, 18.0],
        [2000, h(1), 220045, 80.0],
    ], ["stay_id", "charttime", "itemid", "valuenum"])
    le = _df([[100, h(5), 50813, 3.5], [100, h(6), 50821, 70.0], [100, h(6), 50816, 50.0], [100, h(-3), 50912, 1.1]],
             ["hadm_id", "charttime", "itemid", "valuenum"])
    pe = _df([[1000, h(2), h(5), 225792]], ["stay_id", "starttime", "endtime", "itemid"])
    ie = _df([[1000, h(10), h(12), 221906]], ["stay_id", "starttime", "endtime", "itemid"])
    return {"icustays": icu, "admissions": adm, "patients": pts, "chartevents": ce, "labevents": le,
            "procedureevents": pe, "inputevents": ie}


def test_mimic_cohort_gcs_units_flags_and_first_stay():
    df, ex = oc.build_mimic(mimic_tables(), "worst24")
    assert ex["all_unit_stays"] == 3 and ex["after_first_icu_stay_per_patient"] == 2 and len(df) == 2
    r = df.set_index("stay").loc[1000]
    assert r["gcs_min"] == 11 and r["mortality"] == 1 and r["age"] == 60
    assert r["heart_rate_max"] == 120 and r["temperature_min"] == pytest.approx(38.0)   # 100.4 F
    assert r["lactate_max"] == 3.5 and r["po2_min"] == 70 and r["fio2_max"] == pytest.approx(0.5)
    assert np.isnan(r["creatinine_max"])      # drawn 3 h before ICU admission: outside the [0, 24 h] window
    assert r["vent_flag"] == 1 and r["vasopressor_flag"] == 1


def test_mimic_landmark_excludes_short_stays_and_late_values():
    df, ex = oc.build_mimic(mimic_tables(), "landmark24")
    assert list(df["stay"]) == [1000]
    r = df.iloc[0]
    assert r["heart_rate_max"] == 95 and r["sbp_min"] == 90 and r["spo2_min"] == 94   # 190 at 25 h never used


# --- parity: the training rows are what the service would have computed at the landmark -------------------------
SERVICE_FEATURE = {"ph": "arterial_ph"}


def test_landmark_features_equal_the_services_snapshot_for_the_same_data():
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    ev = pd.DataFrame([
        (1, 3.0, "heart_rate", 150.0), (1, 21.0, "heart_rate", 99.0), (1, 23.0, "heart_rate", 108.0),
        (1, 22.0, "resp_rate", 26.0), (1, 23.4, "spo2", 91.0), (1, 23.5, "spo2", 93.0), (1, 5.0, "spo2", 70.0),
        (1, 23.0, "sbp", 85.0), (1, 23.0, "dbp", 50.0), (1, 23.0, "map", 62.0), (1, 22.5, "temperature", 38.4),
        (1, 4.0, "gcs", 8.0), (1, 20.0, "gcs", 12.0), (1, 2.0, "lactate", 5.0), (1, 15.0, "lactate", 2.0),
        (1, 6.0, "creatinine", 2.2), (1, 18.0, "creatinine", 1.4), (1, 6.0, "bilirubin", 3.0),
        (1, 7.0, "platelets", 90.0), (1, 19.0, "platelets", 120.0), (1, 9.0, "wbc", 18.0), (1, 19.0, "wbc", 3.0),
        (1, 8.0, "pao2", 55.0), (1, 12.0, "pao2", 80.0), (1, 23.0, "fio2", 0.6), (1, 10.0, "ph", 7.2),
        (1, 11.0, "ph", 7.3), (1, 6.5, "bun", 50.0), (1, 14.0, "bun", 30.0), (1, 1.0, "vent", 1.0),
    ], columns=oc.EVENT_COLS)
    stays = pd.DataFrame({"stay": [1], "age": [70.0], "gender": ["M"], "race": ["WHITE"], "mortality": [0], "los_h": [48.0]})
    row = oc.assemble(stays, ev, "landmark24")[0].iloc[0].to_dict()
    trained = ma.snapshot_from_row({k: ("" if (isinstance(v, float) and np.isnan(v)) else str(v)) for k, v in row.items()})[0]

    ms = [mapping.Measurement(SERVICE_FEATURE.get(r.var, r.var), r.value, base + timedelta(hours=r.t), "x")
          for r in ev.itertuples() if r.var != "vent"]
    served, _, _ = mapping.build_snapshot(ms, base + timedelta(hours=24), patient={"gender": "male"})
    served["age"] = 70.0
    served["mechanical_ventilation"] = True     # icump.py: flags use the last 24 h of evidence
    x_trained, miss_t = mm.featurize(trained)
    x_served, miss_s = mm.featurize(served)
    # the service leaves an absent "on vasopressors" flag out (reported as missing; contributes 0), training says False (0)
    assert set(miss_s) - set(miss_t) <= {"vasopressors", "ventilated"} and set(miss_t) <= set(miss_s)
    assert x_trained == pytest.approx(x_served)


# --- evaluation utilities -------------------------------------------------------------------------------------------
def test_auc_matches_the_reference_implementation_and_handles_ties():
    from services import validation_metrics as vm
    rng = np.random.default_rng(1)
    p = np.round(rng.random(300), 1)       # many ties
    y = (rng.random(300) < p).astype(int)
    assert me.auc(p, y) == pytest.approx(vm.auroc(p.tolist(), y.tolist()))
    assert np.isnan(me.auc(p, np.zeros(300)))


def test_nested_cv_is_out_of_fold_and_reproducible():
    rng = np.random.default_rng(3)
    X = rng.normal(size=(400, 3))
    y = (rng.random(400) < 1 / (1 + np.exp(-(X[:, 0] * 1.5 - 1.5)))).astype(float)
    a, chosen = me.nested_oof(X, y, repeats=2, folds=4, seed=5)
    b, _ = me.nested_oof(X, y, repeats=2, folds=4, seed=5)
    assert a.shape == (2, 400) and np.array_equal(a, b) and set(chosen) <= set(me.L2_GRID)
    assert me.auc(a[0], y) > 0.7
    rep = me.report(a, y, reps=40)
    assert rep["auroc"]["lo"] <= rep["auroc"]["value"] <= rep["auroc"]["hi"]
    d = me.paired_difference(me.brier, a, a, y, reps=20)
    assert d["value"] == 0 and d["lo"] == 0 and d["hi"] == 0
    assert 0 <= me.expected_calibration_error(a[0], y) < 0.2


def test_adapter_reads_vasopressors_and_worse_wbc_side():
    snap, _ = ma.snapshot_from_row({"vasopressor_flag": "1", "wbc_min": "1.5", "wbc_max": "9"})
    assert snap["vasopressors"] is True and snap["wbc"] == 1.5      # 1.5 is further from 8 than 9
    snap, _ = ma.snapshot_from_row({"wbc_max": "11"})
    assert snap["vasopressors"] is False and snap["wbc"] == 11.0
