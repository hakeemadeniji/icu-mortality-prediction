"""Mortality model integrity/explainability, alert policy, guideline library, write-back resources."""

import json
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from core.config import settings
from fhir import resources as fres
from services import alert_policy as ap
from services import guidelines, pipeline, synthetic_cohort
from services import mortality_model as mm

NOW = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def model():
    return mm.MortalityModel.load(settings.MODEL_PATH)


SICK = {"age": 78, "heart_rate": 128, "sbp": 82, "dbp": 45, "resp_rate": 30, "temperature": 38.9,
        "spo2": 88, "fio2": 0.5, "pao2": 60, "gcs": 11, "lactate": 5.2, "creatinine": 2.8, "bilirubin": 2.5,
        "platelets": 70, "wbc": 19, "arterial_ph": 7.21, "bun": 48, "vasopressors": True,
        "mechanical_ventilation": True, "on_supplemental_o2": True}
WELL = {"age": 45, "heart_rate": 76, "sbp": 124, "dbp": 74, "resp_rate": 14, "temperature": 36.8, "spo2": 98,
        "fio2": 0.21, "gcs": 15, "lactate": 0.9, "creatinine": 0.8, "platelets": 250, "wbc": 7}


def test_contributions_sum_exactly_to_the_logit(model):
    r = model.predict(SICK)
    assert sum(d["log_odds"] for d in r["drivers"]) + model.intercept == pytest.approx(r["logit"], abs=1e-3)
    assert r["probability"] > model.predict(WELL)["probability"]
    assert r["missing"] == [] and r["completeness"] == 1.0


def test_missing_inputs_are_reported_and_treated_as_normal(model):
    r = model.predict({"age": 60})
    assert set(r["missing"]) == {f.name for f in mm.FEATURES} - {"age_over_60"}
    assert r["probability"] == pytest.approx(r["baseline_probability"], abs=1e-4)


def test_monotone_in_lactate(model):
    ps = [model.predict({**WELL, "lactate": v})["probability"] for v in (1, 2, 4, 8)]
    assert ps == sorted(ps)


def test_tampered_artifact_is_refused(tmp_path):
    art = json.loads(open(settings.MODEL_PATH, encoding="utf-8").read())
    art["features"][0]["coef"] += 0.5
    with pytest.raises(mm.ModelIntegrityError):
        mm.MortalityModel(art)
    with pytest.raises(mm.ModelIntegrityError):
        mm.MortalityModel.load(settings.MODEL_PATH, pin_sha256="0" * 64)


def test_irls_recovers_known_coefficients():
    rng = np.random.default_rng(0)
    X = rng.normal(size=(20000, 2))
    y = (rng.random(20000) < 1 / (1 + np.exp(-(-1 + 2 * X[:, 0] - X[:, 1])))).astype(float)
    b0, b = mm.fit_logistic(X, y, l2=0.0)
    assert b0 == pytest.approx(-1, abs=0.1) and b == pytest.approx([2, -1], abs=0.1)


def test_recalibration_produces_a_new_sealed_version(model):
    snaps, ys = synthetic_cohort.generate_cohort(n=800, seed=5)
    art = mm.recalibrate(model, snaps, ys, version="2.0.1-site")
    new = mm.MortalityModel(art)
    assert new.sha256 != model.sha256 and new.version == "2.0.1-site"
    assert "recalibrated" in art["notes"][-1]


def evaluation(model, snap, timepoints=None):
    return pipeline.evaluate(snap, timepoints=timepoints, model=model)


def test_tiers(model):
    assert evaluation(model, SICK)["tier"] == "emergency"
    assert evaluation(model, WELL)["tier"] in ("none", "watch")
    red = {**WELL, "resp_rate": 26}             # single NEWS2 parameter = 3
    r = evaluation(model, red)
    assert r["tier"] == "urgent" and any(x["code"] == "news2-red" for x in r["reasons"])


def test_rising_news2_raises_one_tier_but_never_to_emergency(model):
    tps = [{"hours": 0, "snapshot": WELL}, {"hours": 4, "snapshot": {**WELL, "resp_rate": 22, "heart_rate": 112,
                                                                    "spo2": 94}}]
    r = evaluation(model, tps[-1]["snapshot"], tps)
    assert any(x["code"] == "news2-rising" for x in r["reasons"])
    assert r["tier"] in ("watch", "urgent")


def test_summary_and_actions_are_deterministic_and_cited(model):
    a, b = evaluation(model, SICK), evaluation(model, SICK)
    assert a["summary"] == b["summary"] and a["input_hash"] == b["input_hash"]
    assert a["actions"] and all(x["source"] for x in a["actions"])
    assert a["guideline_library"] == guidelines.LIBRARY_VERSION


CFG = ap.PolicyConfig(resolve_after=2, escalate_minutes=2, max_escalation=2)


@pytest.mark.parametrize("active,tier,streak,action,notify", [
    (None, "watch", 0, "none", False),
    (None, "urgent", 0, "raise", True),
    ({"tier": "urgent"}, "emergency", 0, "upgrade", True),
    ({"tier": "urgent"}, "urgent", 0, "keep", False),          # suppression
    ({"tier": "urgent"}, "watch", 1, "keep", False),           # hysteresis
    ({"tier": "urgent"}, "watch", 2, "resolve", False),
])
def test_decide(active, tier, streak, action, notify):
    d = ap.decide(active, tier, streak, NOW, CFG)
    assert (d.action, d.notify) == (action, notify)


def test_escalation_due():
    a = {"status": "active", "escalation_level": 0, "last_sent_at": NOW - timedelta(minutes=3)}
    assert ap.escalation_due(a, NOW, CFG)
    assert not ap.escalation_due({**a, "status": "acknowledged"}, NOW, CFG)
    assert not ap.escalation_due({**a, "escalation_level": 2}, NOW, CFG)
    assert not ap.escalation_due({**a, "last_sent_at": NOW - timedelta(minutes=1)}, NOW, CFG)


def test_writeback_bundle(model):
    r = evaluation(model, SICK)
    b = fres.build_writeback(r, patient_ref="Patient/p1", encounter_ref="Encounter/e1",
                             basis={"lactate": "Observation/o9", "hr": "HL7:ctrl#OBX-1"})
    types = [e["resource"]["resourceType"] for e in b["entry"]]
    assert b["type"] == "transaction" and types.count("RiskAssessment") == 1
    assert "Flag" in types and "Task" in types and types[-1] == "Provenance"
    ra = next(e["resource"] for e in b["entry"] if e["resource"]["resourceType"] == "RiskAssessment")
    assert ra["prediction"][0]["probabilityDecimal"] == r["model"]["probability"]
    assert ra["basis"] == [{"reference": "Observation/o9"}]          # HL7 sources are not FHIR refs
    prov = b["entry"][-1]["resource"]
    assert len(prov["target"]) == len(b["entry"]) - 1
    assert all(e["fullUrl"].startswith("urn:uuid:") for e in b["entry"])

    calm = fres.build_writeback(evaluation(model, WELL), patient_ref="Patient/p2")
    assert not {"Flag", "Task"} & {e["resource"]["resourceType"] for e in calm["entry"]}


def test_subscription_resource_follows_backport_ig():
    s = fres.subscription("https://icu-mp/hook", "x", "http://topic", "Observation?category=vital-signs")
    assert s["channel"]["type"] == "rest-hook" and s["status"] == "requested"
    assert s["channel"]["_payload"]["extension"][0]["valueCode"] == "id-only"
    assert s["_criteria"]["extension"][0]["valueString"] == "Observation?category=vital-signs"


def test_audit_chain_survives_concurrent_writers(db_url):
    """FastAPI runs sync endpoints on a thread pool: simultaneous audits must not fork the chain."""
    from concurrent.futures import ThreadPoolExecutor
    from services.store import Store
    st = Store(db_url("c.db"))
    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(lambda i: st.audit(f"user-{i % 8}", "read-patient", f"p{i}"), range(200)))
    v = st.verify_audit()
    st.close()
    assert v["intact"] and v["rows_checked"] == 200, v


def test_not_assessed_gate_never_withholds_an_alert():
    from services import pipeline
    from services.alert_policy import PolicyConfig
    quiet = pipeline.evaluate({"age": 70, "heart_rate": 80, "resp_rate": 16, "spo2": 97})
    assert quiet["assessed"] and quiet["tier"] in ("none", "watch") and quiet["vitals"]["sufficient"]
    two = pipeline.evaluate({"age": 70, "heart_rate": 80, "map": 80})          # MAP counts as blood pressure
    assert not two["assessed"] and two["vitals"]["current"] == ["heart rate", "blood pressure"]
    assert two["model"] is None and "no current respiratory rate, SpO2, temperature" in two["summary"]
    fired = pipeline.evaluate({"age": 70, "lactate": 5.0})                     # a rule fires with no vital signs
    assert fired["assessed"] and fired["tier"] == "urgent" and not fired["vitals"]["sufficient"]
    off = pipeline.evaluate({"age": 70}, policy=PolicyConfig(min_current_vitals=0))
    assert off["assessed"] and off["summary"].startswith("No alert")
