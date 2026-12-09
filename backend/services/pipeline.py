"""
The ICU-MP evaluation pipeline: snapshot (+ recent history) -> explained result.

    score   -> 11 published scores + trends + calibrated mortality model (+ shadow challenger)
    decide  -> alert tier and reasons (alert_policy.compute_tier)
    gate    -> "not assessed" instead of "no alert" when too few vital signs are current
    explain -> model drivers, score components that fired, cited guideline actions,
               and a one-line summary built from fixed templates (no generated text)

Deterministic: the same inputs and versions always give the same output. Every result
carries the engine, model and guideline-library versions plus an input hash.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from services import alert_policy, clinical_scores, clinical_trends, guidelines
from services.mortality_model import MortalityModel

PIPELINE_VERSION = "2.0.0"

_TIER_WORD = {"none": "No alert", "watch": "Watch", "urgent": "Urgent review", "emergency": "Emergency"}


def _summary(tier: str, reasons: List[Dict[str, str]], model: Optional[Dict[str, Any]]) -> str:
    parts = [_TIER_WORD[tier]]
    shown = [r["text"] for r in reasons if r["code"] != "mortality-risk"][:3]
    if model:
        shown.append(f"estimated mortality {model['probability']:.0%}")
    if shown:
        parts.append(" · ".join(shown))
    if model and model["drivers"]:
        top = [d["label"].lower() for d in model["drivers"] if d["log_odds"] > 0][:3]
        if top:
            parts.append("main drivers: " + ", ".join(top))
    return " — ".join(parts)


# "No alert" is a statement about the patient, so it needs current observations behind it.
# Blood pressure counts when either systolic or mean pressure is present.
CORE_VITALS = (("heart rate", ("heart_rate",)), ("respiratory rate", ("resp_rate",)),
               ("blood pressure", ("sbp", "map")), ("SpO2", ("spo2",)), ("temperature", ("temperature",)))


def vitals_status(snap: Dict[str, Any], minimum: int) -> Dict[str, Any]:
    """Which core vital signs are current, and whether that is enough to call a patient "no alert"."""
    current = [name for name, keys in CORE_VITALS if any(snap.get(k) is not None for k in keys)]
    return {"current": current, "missing": [name for name, _ in CORE_VITALS if name not in current],
            "required": minimum, "sufficient": len(current) >= minimum}


def evaluate(snapshot: Dict[str, Any], *, timepoints: Optional[List[Dict[str, Any]]] = None,
             model: Optional[MortalityModel] = None, challenger: Optional[MortalityModel] = None,
             policy: Optional[alert_policy.PolicyConfig] = None) -> Dict[str, Any]:
    policy = policy or alert_policy.PolicyConfig()
    snap = dict(snapshot)
    assessment = clinical_scores.assess(snap)
    trends = clinical_trends.assess_trends(timepoints) if timepoints and len(timepoints) >= 2 else None
    m = model.predict(snap) if model else None
    shadow = challenger.predict(snap) if challenger else None

    result: Dict[str, Any] = {
        "pipeline_version": PIPELINE_VERSION,
        "engine_version": assessment["engine_version"],
        "guideline_library": guidelines.LIBRARY_VERSION,
        "input_hash": assessment["input_hash"],
        "snapshot": snap,
        "assessment": assessment,
        "trends": trends,
        "model": m,
    }
    tier, reasons = alert_policy.compute_tier(result, policy)
    result["tier"] = tier
    result["reasons"] = reasons
    result["actions"] = guidelines.actions_for([r["code"] for r in reasons])
    result["fired_components"] = [
        {"score": s["name"], "component": c["name"], "value": c["value"], "points": c["points"]}
        for s in assessment["scores"] if s.get("computable") and s["key"] in ("news2", "sofa", "qsofa")
        for c in s.get("components", []) if (c.get("points") or 0) > 0
    ]
    # A rule that fires is valid whatever else is missing, so an alert is never withheld. With no
    # rule firing and too few current vital signs, "no alert" would only reflect absence of data:
    # the result is "not assessed" and the mortality estimate, which would rest on assumed-normal
    # values, is not shown, stored or written back.
    v = result["vitals"] = vitals_status(snap, policy.min_current_vitals)
    result["assessed"] = tier != "none" or v["sufficient"]
    if not result["assessed"]:
        result["model"] = None
        result["summary"] = (f"Not assessed — {len(v['current'])} of {len(CORE_VITALS)} core vital signs are current, "
                             f"at least {v['required']} are needed (no current {', '.join(v['missing'])})")
        return result
    result["summary"] = _summary(tier, reasons, m)
    if shadow is not None:
        result["_shadow"] = shadow  # stored for evaluation; stripped before display
    return result


def public_view(result: Dict[str, Any]) -> Dict[str, Any]:
    """The result as shown to clinicians (shadow-mode output removed)."""
    return {k: v for k, v in result.items() if not k.startswith("_")}
