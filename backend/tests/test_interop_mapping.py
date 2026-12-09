"""Terminology, unit conversion and FHIR -> snapshot mapping."""

from datetime import datetime, timedelta, timezone

import pytest

from fhir import mapping
from fhir import terminology as term

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


def obs(code, value, unit, hours_ago=0.5, system="http://loinc.org", status="final", oid=None):
    return {"resourceType": "Observation", "id": oid or f"{code}-{hours_ago}", "status": status,
            "code": {"coding": [{"system": system, "code": code}]},
            "effectiveDateTime": (NOW - timedelta(hours=hours_ago)).isoformat(),
            "valueQuantity": {"value": value, "code": unit}}


@pytest.mark.parametrize("system,code,display,feature", [
    ("http://loinc.org", "8867-4", None, "heart_rate"),
    ("LN", "2524-7", None, "lactate"),
    ("urn:iso:std:iso:11073:10101", "150456", "MDC_PULS_OXIM_SAT_O2", "spo2"),
    ("MDC", "150364", "MDC_TEMP_BODY", "temperature"),
    ("MDC", "MDC_PRESS_BLD_ART_MEAN", None, "map"),
    ("http://loinc.org", "99999-9", None, None),
    ("http://snomed.info/sct", "8867-4", None, None),
])
def test_feature_for(system, code, display, feature):
    assert term.feature_for(system, code, display) == feature


@pytest.mark.parametrize("feature,value,unit,expected", [
    ("temperature", 98.6, "[degF]", 37.0),
    ("temperature", 37.2, "Cel", 37.2),
    ("creatinine", 176.84, "umol/L", 2.0),
    ("bilirubin", 34.2, "umol/L", 2.0),
    ("bun", 10.0, "mmol/L", 28.01),
    ("lactate", 36.03, "mg/dL", 4.0),
    ("pao2", 10.0, "kPa", 75.0),
    ("fio2", 40, "%", 0.4),
    ("wbc", 12500, "/uL", 12.5),
    ("hematocrit", 0.42, "L/L", 42.0),
    ("spo2", 95, "MDC_DIM_PERCENT", 95),
])
def test_unit_conversion(feature, value, unit, expected):
    assert term.to_engine_unit(feature, value, unit) == pytest.approx(expected, abs=0.01)


def test_unconvertible_unit_is_rejected_not_guessed():
    assert term.to_engine_unit("creatinine", 1.0, "g/L") is None
    q = mapping.Quality()
    ms = mapping.measurements_from_observations([obs("2160-0", 1.0, "g/L")], q)
    assert ms == [] and q.unit_rejected


def test_bp_panel_components_and_status_rules():
    panel = {"resourceType": "Observation", "id": "bp1", "status": "final",
             "code": {"coding": [{"system": "http://loinc.org", "code": "85354-9"}]},
             "effectiveDateTime": (NOW - timedelta(minutes=10)).isoformat(),
             "component": [
                 {"code": {"coding": [{"system": "http://loinc.org", "code": "8480-6"}]},
                  "valueQuantity": {"value": 88, "code": "mm[Hg]"}},
                 {"code": {"coding": [{"system": "http://loinc.org", "code": "8462-4"}]},
                  "valueQuantity": {"value": 50, "code": "mm[Hg]"}}]}
    q = mapping.Quality()
    ms = mapping.measurements_from_observations(
        [panel, obs("8867-4", 140, "/min", status="entered-in-error"),
         obs("9279-1", 24, "/min", status="preliminary")], q)
    feats = {m.feature: m.value for m in ms}
    assert feats == {"sbp": 88, "dbp": 50, "resp_rate": 24}
    assert q.excluded_status == 1 and q.unvalidated == 1


def test_snapshot_rules_latest_vital_worst_lab_stale_and_urine():
    ms = mapping.measurements_from_observations([
        obs("8867-4", 90, "/min", hours_ago=3), obs("8867-4", 120, "/min", hours_ago=0.2, oid="hr2"),
        obs("9279-1", 30, "/min", hours_ago=6),                     # stale vital (> 4 h)
        obs("2524-7", 4.2, "mmol/L", hours_ago=20), obs("2524-7", 2.0, "mmol/L", hours_ago=1, oid="lac2"),
        obs("777-3", 80, "10*3/uL", hours_ago=30),                  # outside 24 h lab window
        obs("9187-6", 300, "mL", hours_ago=10),                     # urine charted over 10 h only
    ])
    snap, basis, q = mapping.build_snapshot(ms, NOW)
    assert snap["heart_rate"] == 120 and basis["heart_rate"] == "Observation/hr2"
    assert snap["lactate"] == 4.2                                   # worst (max) in 24 h
    assert "resp_rate" not in snap and any("resp_rate" in s for s in q.stale)
    assert "platelets" not in snap
    assert "urine_output_ml" not in snap and q.notes


def test_patient_conditions_meds_procedures():
    patient = {"resourceType": "Patient", "id": "p", "birthDate": "1950-12-09", "gender": "female"}
    conds = [{"resourceType": "Condition", "id": "c1",
              "clinicalStatus": {"coding": [{"code": "active"}]},
              "code": {"coding": [{"system": term.ICD10CM, "code": "C78.7"}]}},
             {"resourceType": "Condition", "id": "c2",
              "clinicalStatus": {"coding": [{"code": "resolved"}]},
              "code": {"coding": [{"system": term.ICD10CM, "code": "B20"}]}}]
    meds = [{"resourceType": "MedicationAdministration", "id": "m1", "status": "in-progress",
             "medicationCodeableConcept": {"coding": [{"system": term.RXNORM, "code": "7512"}]}}]
    procs = [{"resourceType": "Procedure", "id": "v1", "status": "in-progress",
              "code": {"coding": [{"system": term.SNOMED, "code": "40617009"}]}}]
    snap, basis, _ = mapping.build_snapshot([], NOW, patient=patient, conditions=conds,
                                            medication_administrations=meds, procedures=procs)
    assert snap["age"] == 75 and snap["sex"] == "F"
    assert snap["metastatic_cancer"] is True and "aids" not in snap
    assert snap["vasopressors"] is True and basis["vasopressors"] == "MedicationAdministration/m1"
    assert snap["mechanical_ventilation"] is True


def test_snapshot_from_bundle_and_timepoints():
    entries = [{"resource": {"resourceType": "Patient", "id": "p1", "birthDate": "1960-01-01"}}]
    for h in range(0, 7):
        entries.append({"resource": obs("8867-4", 80 + 8 * h, "/min", hours_ago=6 - h, oid=f"hr{h}")})
        entries.append({"resource": obs("9279-1", 14 + 2 * h, "/min", hours_ago=6 - h, oid=f"rr{h}")})
    m = mapping.snapshot_from_bundle({"resourceType": "Bundle", "entry": entries})
    assert m["snapshot"]["heart_rate"] == 128
    assert len(m["timepoints"]) >= 6
    assert m["patient"]["id"] == "p1"
