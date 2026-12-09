"""Smoke test of the real-data training flow on a randomly generated (not patient) cohort CSV."""

import csv
import json
from argparse import Namespace

import numpy as np

import train_model
from core.config import BACKEND_DIR
from services import mortality_model as mm


def _write_cohort(path, n=260, seed=0):
    rng = np.random.default_rng(seed)
    cols = ["age", "gender", "race", "heart_rate_max", "resp_rate_max", "sbp_min", "dbp_min", "mbp_min", "temperature_min",
            "temperature_max", "spo2_min", "gcs_min", "wbc_max", "platelets_min", "bilirubin_max", "creatinine_max", "bun_max",
            "lactate_max", "po2_min", "fio2_max", "ph_min", "vent_flag", "vasopressor_flag", "mortality"]
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for _ in range(n):
            sick = rng.random()
            died = int(rng.random() < 0.05 + 0.5 * sick ** 2)
            w.writerow({"age": int(rng.integers(30, 90)), "gender": rng.choice(["M", "F"]),
                        "race": rng.choice(["WHITE", "BLACK/AFRICAN AMERICAN", "ASIAN"]),
                        "heart_rate_max": 70 + 70 * sick + rng.normal(0, 5), "resp_rate_max": 14 + 18 * sick,
                        "sbp_min": 130 - 50 * sick, "dbp_min": 70 - 20 * sick, "mbp_min": 90 - 30 * sick,
                        "temperature_min": 36.8, "temperature_max": 37.2 + sick, "spo2_min": 99 - 10 * sick,
                        "gcs_min": 15 - int(6 * sick), "wbc_max": 8 + 10 * sick, "platelets_min": 250 - 150 * sick,
                        "bilirubin_max": 0.8 + 3 * sick, "creatinine_max": 0.9 + 2 * sick, "bun_max": 15 + 40 * sick,
                        "lactate_max": 1 + 5 * sick if rng.random() < 0.4 else "", "po2_min": 90 - 40 * sick,
                        "fio2_max": 0.3 + 0.5 * sick, "ph_min": 7.42 - 0.2 * sick,
                        "vent_flag": int(sick > 0.7), "vasopressor_flag": int(sick > 0.8), "mortality": died})


def _args(tmp_path, cohort, **kw):
    base = dict(cohort_csv=str(cohort), external_csv=str(cohort), external_label="test external",
                baseline=str(BACKEND_DIR / "model_registry" / "icu-mp-mortality-synthetic.json"),
                cohort_summary=None, view_name="landmark24", repeats=1, boot=20, seed=1, version="9.9.9-test",
                site_validated=False, artifact=str(tmp_path / "m.json"), card=str(tmp_path / "card.md"))
    return Namespace(**{**base, **kw})


def test_real_flow_writes_a_sealed_artifact_and_a_card(tmp_path):
    cohort = tmp_path / "c.csv"
    _write_cohort(cohort)
    train_model.main_real(_args(tmp_path, cohort))
    model = mm.MortalityModel.load(tmp_path / "m.json")
    art = model.artifact
    assert art["version"] == "9.9.9-test" and art["training"]["synthetic"] is False
    assert art["training"]["site_validated"] is False and "Not for clinical use" in art["notes"][0]
    m = art["metrics"]
    assert set(m["promotion_rule"]) >= {"discrimination_at_least_as_good", "calibration_clearly_not_worse"}
    assert m["external_validation"]["n"] == m["cohort"]["n"] and 0.5 < m["auroc"] <= 1
    assert set(m["policy_tiers"]) == {"rules_only", "synthetic_model", "real_model_out_of_fold"}
    card = (tmp_path / "card.md").read_text(encoding="utf-8")
    for heading in ("## Internal performance", "## External validation", "## Promotion rule", "## Effect on alert tiers",
                    "## Limitations"):
        assert heading in card
    assert json.loads((tmp_path / "m.json").read_text())["sha256"] == model.sha256


def test_site_validated_attestation_is_recorded(tmp_path):
    cohort = tmp_path / "c.csv"
    _write_cohort(cohort, n=200, seed=2)
    train_model.main_real(_args(tmp_path, cohort, external_csv=None, site_validated=True))
    art = json.loads((tmp_path / "m.json").read_text())
    assert art["training"]["site_validated"] is True and art["metrics"]["external_validation"] is None
