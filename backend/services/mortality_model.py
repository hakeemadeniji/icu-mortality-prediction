"""
ICU-MP mortality model — a calibrated, fully transparent logistic regression.

Why logistic regression and not a deep network for the deployed model:
  * every prediction decomposes EXACTLY into per-feature log-odds contributions,
    so the explanation is the model, not an approximation of it;
  * it is small enough to lock, hash and review line by line (IEC 62304 / PCCP);
  * on tabular first-day ICU data, well-specified logistic models remain
    competitive with deep models in external validation. The multimodal
    deep-learning work lives in research/ as the challenger track: it can be promoted
    only if it beats this model on external validation.

Features are clinically shaped transforms of the engine snapshot ("distance from
normal"). A missing value contributes 0 (treated as normal) — the convention of
APACHE II / SAPS II — and is reported in ``missing`` so the clinician sees it.

The artifact is JSON: coefficients, transforms, training metadata, metrics and a
SHA-256 over its canonical content. Loading verifies the hash, and settings.MODEL_SHA256
pins the exact validated version.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np


def _g(s: Dict[str, Any], k: str) -> Optional[float]:
    v = s.get(k)
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _map(s):
    m = _g(s, "map")
    if m is not None:
        return m
    sbp, dbp = _g(s, "sbp"), _g(s, "dbp")
    return (sbp + 2 * dbp) / 3 if sbp is not None and dbp is not None else None


def _pf(s):
    pao2, fio2 = _g(s, "pao2"), _g(s, "fio2")
    if pao2 is None or fio2 is None:
        return None
    fio2 = fio2 / 100 if fio2 > 1 else fio2
    return pao2 / fio2 if fio2 > 0 else None


def _hinge_above(k, t, scale):
    def f(s):
        v = _g(s, k)
        return None if v is None else max(v - t, 0.0) / scale
    return f


def _hinge_below(k, t, scale):
    def f(s):
        v = _g(s, k)
        return None if v is None else max(t - v, 0.0) / scale
    return f


def _flag(k):
    def f(s):
        v = s.get(k)
        return None if v is None else (1.0 if bool(v) else 0.0)
    return f


@dataclass(frozen=True)
class Feature:
    name: str
    label: str           # clinician-facing
    inputs: Tuple[str, ...]
    fn: Callable[[Dict[str, Any]], Optional[float]]
    describe: str        # transform, for the model card


FEATURES: List[Feature] = [
    Feature("age_over_60", "Age", ("age",), lambda s: None if _g(s, "age") is None else (_g(s, "age") - 60) / 10,
            "(age − 60) / 10 years; negative below 60"),
    Feature("hr_high", "Tachycardia", ("heart_rate",), _hinge_above("heart_rate", 100, 10),
            "max(HR − 100, 0) / 10 bpm"),
    Feature("map_low", "Low mean arterial pressure", ("map", "sbp", "dbp"),
            lambda s: None if _map(s) is None else max(70 - _map(s), 0) / 10, "max(70 − MAP, 0) / 10 mmHg"),
    Feature("rr_high", "Tachypnoea", ("resp_rate",), _hinge_above("resp_rate", 20, 5), "max(RR − 20, 0) / 5"),
    Feature("temp_dev", "Temperature derangement", ("temperature",),
            lambda s: None if _g(s, "temperature") is None else abs(_g(s, "temperature") - 37.0),
            "|T − 37 °C|"),
    Feature("spo2_low", "Low SpO2", ("spo2",), _hinge_below("spo2", 94, 2), "max(94 − SpO2, 0) / 2 %"),
    Feature("gcs_deficit", "Reduced consciousness (GCS)", ("gcs",),
            lambda s: None if _g(s, "gcs") is None else 15 - _g(s, "gcs"), "15 − GCS"),
    Feature("lactate", "Lactate", ("lactate",),
            lambda s: None if _g(s, "lactate") is None else min(max(_g(s, "lactate") - 1.0, 0), 15),
            "max(lactate − 1, 0) mmol/L, capped at 15"),
    Feature("creat_high", "Raised creatinine", ("creatinine",), _hinge_above("creatinine", 1.2, 1),
            "max(creatinine − 1.2, 0) mg/dL"),
    Feature("bili_high", "Raised bilirubin", ("bilirubin",), _hinge_above("bilirubin", 1.2, 1),
            "max(bilirubin − 1.2, 0) mg/dL"),
    Feature("plt_low", "Low platelets", ("platelets",), _hinge_below("platelets", 150, 50),
            "max(150 − platelets, 0) / 50 ×10³/µL"),
    Feature("wbc_dev", "Abnormal white cell count", ("wbc",),
            lambda s: None if _g(s, "wbc") is None else max(_g(s, "wbc") - 12, 0) / 5 + max(4 - _g(s, "wbc"), 0) / 2,
            "max(WBC − 12, 0)/5 + max(4 − WBC, 0)/2"),
    Feature("pf_low", "Low PaO2/FiO2", ("pao2", "fio2"),
            lambda s: None if _pf(s) is None else max(400 - _pf(s), 0) / 100, "max(400 − P/F, 0) / 100"),
    Feature("ph_low", "Acidaemia", ("arterial_ph",), _hinge_below("arterial_ph", 7.35, 0.1),
            "max(7.35 − pH, 0) / 0.1"),
    Feature("bun_high", "Raised urea nitrogen", ("bun",), _hinge_above("bun", 20, 10),
            "max(BUN − 20, 0) / 10 mg/dL"),
    Feature("ventilated", "Mechanical ventilation", ("mechanical_ventilation",), _flag("mechanical_ventilation"),
            "1 if ventilated"),
    Feature("vasopressors", "Vasopressor support", ("vasopressors",), _flag("vasopressors"),
            "1 if on vasopressors"),
]
FEATURE_INDEX = {f.name: f for f in FEATURES}


def featurize(snapshot: Dict[str, Any]) -> Tuple[np.ndarray, List[str]]:
    """Feature vector (missing -> 0) and the list of missing feature names."""
    x, missing = [], []
    for f in FEATURES:
        v = f.fn(snapshot)
        if v is None or (isinstance(v, float) and math.isnan(v)):
            missing.append(f.name)
            v = 0.0
        x.append(float(v))
    return np.asarray(x, dtype=float), missing


def _sigmoid(z):
    return 1.0 / (1.0 + np.exp(-np.clip(z, -35, 35)))


# ---------------------------------------------------------------------------
# Training
# ---------------------------------------------------------------------------
def fit_logistic(X: np.ndarray, y: np.ndarray, l2: float = 1.0, iters: int = 50) -> Tuple[float, np.ndarray]:
    """L2-penalised logistic regression by Newton–Raphson (IRLS). Intercept unpenalised."""
    n, p = X.shape
    Xa = np.hstack([np.ones((n, 1)), X])
    w = np.zeros(p + 1)
    pen = np.full(p + 1, l2)
    pen[0] = 0.0
    for _ in range(iters):
        mu = _sigmoid(Xa @ w)
        grad = Xa.T @ (mu - y) + pen * w
        W = mu * (1 - mu)
        H = (Xa * W[:, None]).T @ Xa + np.diag(pen)
        step = np.linalg.solve(H, grad)
        w -= step
        if np.max(np.abs(step)) < 1e-8:
            break
    return float(w[0]), w[1:]


def calibration_slope_intercept(p: np.ndarray, y: np.ndarray) -> Tuple[float, float]:
    """Logistic recalibration: y ~ a + b·logit(p). Ideal a = 0, b = 1."""
    lp = np.log(np.clip(p, 1e-6, 1 - 1e-6) / (1 - np.clip(p, 1e-6, 1 - 1e-6)))
    a, b = fit_logistic(lp[:, None], y, l2=0.0)
    return float(a), float(b[0])


# ---------------------------------------------------------------------------
# Artifact
# ---------------------------------------------------------------------------
def _canonical(d: Dict[str, Any]) -> bytes:
    body = {k: v for k, v in d.items() if k != "sha256"}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


def seal(artifact: Dict[str, Any]) -> Dict[str, Any]:
    artifact = dict(artifact)
    artifact["sha256"] = hashlib.sha256(_canonical(artifact)).hexdigest()
    return artifact


class ModelIntegrityError(RuntimeError):
    pass


class MortalityModel:
    def __init__(self, artifact: Dict[str, Any]):
        expected = hashlib.sha256(_canonical(artifact)).hexdigest()
        if artifact.get("sha256") != expected:
            raise ModelIntegrityError("model artifact hash does not match its content")
        names = [f["name"] for f in artifact["features"]]
        if names != [f.name for f in FEATURES]:
            raise ModelIntegrityError(f"artifact features {names} do not match this engine")
        self.artifact = artifact
        self.intercept = float(artifact["intercept"])
        self.coef = np.asarray([f["coef"] for f in artifact["features"]], dtype=float)
        self.version = artifact["version"]
        self.model_id = artifact["model_id"]
        self.sha256 = artifact["sha256"]

    @classmethod
    def load(cls, path: str | Path, pin_sha256: str = "") -> "MortalityModel":
        art = json.loads(Path(path).read_text(encoding="utf-8"))
        m = cls(art)
        if pin_sha256 and m.sha256 != pin_sha256:
            raise ModelIntegrityError(f"model sha256 {m.sha256[:12]}… is not the pinned {pin_sha256[:12]}…")
        return m

    def predict(self, snapshot: Dict[str, Any]) -> Dict[str, Any]:
        x, missing = featurize(snapshot)
        contrib = self.coef * x
        logit = self.intercept + float(contrib.sum())
        p = float(_sigmoid(logit))
        drivers = sorted(
            ({"feature": f.name, "label": f.label, "value": round(float(xv), 3),
              "log_odds": round(float(c), 4)}
             for f, xv, c in zip(FEATURES, x, contrib) if abs(c) > 1e-9),
            key=lambda d: -abs(d["log_odds"]))
        return {
            "probability": round(p, 4),
            "logit": round(logit, 4),
            "baseline_probability": round(float(_sigmoid(self.intercept)), 4),
            "drivers": drivers,
            "missing": missing,
            "completeness": round(1 - len(missing) / len(FEATURES), 3),
            "model_id": self.model_id,
            "model_version": self.version,
            "model_sha256": self.sha256,
        }

    def card(self) -> Dict[str, Any]:
        a = self.artifact
        return {k: a[k] for k in a if k not in ("features",)} | {
            "features": [{**f, "label": FEATURE_INDEX[f["name"]].label,
                          "transform": FEATURE_INDEX[f["name"]].describe} for f in a["features"]]}


def build_artifact(intercept: float, coef: Sequence[float], *, version: str, training: Dict[str, Any],
                   metrics: Dict[str, Any], intended_use: Dict[str, Any], notes: List[str]) -> Dict[str, Any]:
    return seal({
        "model_id": "icu-mp-mortality",
        "version": version,
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "outcome": "In-hospital mortality",
        "method": "L2-penalised logistic regression on clinically shaped features (missing = normal)",
        "intercept": round(float(intercept), 6),
        "features": [{"name": f.name, "coef": round(float(c), 6)} for f, c in zip(FEATURES, coef)],
        "training": training,
        "metrics": metrics,
        "intended_use": intended_use,
        "notes": notes,
    })


def recalibrate(model: MortalityModel, snapshots: List[Dict[str, Any]], outcomes: List[int],
                version: str) -> Dict[str, Any]:
    """Local logistic recalibration (intercept + slope) — the change the PCCP pre-authorises.

    Feature weights keep their relative sizes; only calibration-in-the-large and the
    overall slope change. Returns a new sealed artifact for governance review.
    """
    p = np.asarray([model.predict(s)["probability"] for s in snapshots])
    a, b = calibration_slope_intercept(p, np.asarray(outcomes, dtype=float))
    art = dict(model.artifact)
    art.pop("sha256", None)
    art["intercept"] = round(a + b * model.intercept, 6)
    art["features"] = [{"name": f["name"], "coef": round(b * f["coef"], 6)} for f in model.artifact["features"]]
    art["version"] = version
    art["created"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    art["notes"] = list(art.get("notes", [])) + [
        f"Locally recalibrated from {model.version}: intercept a={a:.3f}, slope b={b:.3f}, n={len(outcomes)}."]
    return seal(art)
