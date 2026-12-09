"""
FHIR R4 resources that ICU-MP writes back to the EHR (IF-07), plus AuditEvent (IF-12)
and the Subscription it asks the EHR to create (IF-05).

One evaluation becomes one transaction Bundle:
  RiskAssessment  prediction (probability + qualitative risk), basis = source Observations
  Observation     one per computed score (category survey), derivedFrom = source Observations
  Flag            only for urgent / emergency tiers
  Task            acknowledgement request for urgent / emergency tiers
  Provenance      targets every resource above; agent = Device/icu-mp (with versions)

Codes: ICU-MP's own CodeSystem for score and method codes (a terminology review maps
them to LOINC where equivalents exist); HL7 terminology for categories and risk levels.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

CS_BASE = "https://icu-mp.org/fhir/CodeSystem"
CS_SCORES = f"{CS_BASE}/icu-mp-scores"
CS_METHOD = f"{CS_BASE}/icu-mp-method"
CS_ALERT = f"{CS_BASE}/icu-mp-alert-reason"
DEVICE_ID = "icu-mp"

RISK_PROB = "http://terminology.hl7.org/CodeSystem/risk-probability"
OBS_CAT = "http://terminology.hl7.org/CodeSystem/observation-category"

_QUAL = [(0.05, "negligible", "Negligible likelihood"), (0.15, "low", "Low likelihood"),
         (0.30, "moderate", "Moderate likelihood"), (1.01, "high", "High likelihood")]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ref(r: str) -> Dict[str, str]:
    return {"reference": r}


def _urn() -> str:
    return f"urn:uuid:{uuid.uuid4()}"


def qualitative(p: float) -> Dict[str, Any]:
    for cut, code, disp in _QUAL:
        if p < cut:
            return {"coding": [{"system": RISK_PROB, "code": code, "display": disp}]}
    return {"coding": [{"system": RISK_PROB, "code": "high", "display": "High likelihood"}]}


def device(model_version: str, engine_version: str) -> Dict[str, Any]:
    return {
        "resourceType": "Device", "id": DEVICE_ID,
        "deviceName": [{"name": "ICU-MP ICU mortality & deterioration risk module", "type": "user-friendly-name"}],
        "type": {"text": "Clinical decision support software"},
        "version": [{"type": {"text": "model"}, "value": model_version},
                    {"type": {"text": "scoring-engine"}, "value": engine_version}],
        "note": [{"text": "Decision support only; outputs require clinician review."}],
    }


def _basis_refs(basis: Dict[str, str]) -> List[Dict[str, str]]:
    seen, out = set(), []
    for ref in basis.values():
        if ref and "/" in ref and not ref.startswith("HL7:") and ref not in seen:
            seen.add(ref)
            out.append(_ref(ref))
    return out


def build_writeback(result: Dict[str, Any], *, patient_ref: str, encounter_ref: Optional[str] = None,
                    basis: Optional[Dict[str, str]] = None, occurrence: Optional[str] = None) -> Dict[str, Any]:
    """Transaction Bundle for one evaluation (does not send it)."""
    occurrence = occurrence or _now()
    basis_refs = _basis_refs(basis or {})
    model = result.get("model")
    entries: List[Dict[str, Any]] = []

    def add(res: Dict[str, Any]) -> str:
        url = _urn()
        entries.append({"fullUrl": url, "resource": res,
                        "request": {"method": "POST", "url": res["resourceType"]}})
        return url

    ctx = {"subject": _ref(patient_ref)}
    if encounter_ref:
        ctx["encounter"] = _ref(encounter_ref)

    # Score observations
    for s in result["assessment"]["scores"]:
        if not s.get("computable"):
            continue
        obs = {
            "resourceType": "Observation", "status": "final",
            "category": [{"coding": [{"system": OBS_CAT, "code": "survey", "display": "Survey"}]}],
            "code": {"coding": [{"system": CS_SCORES, "code": s["key"], "display": s["name"]}], "text": s["name"]},
            **ctx, "effectiveDateTime": occurrence, "issued": _now(),
            "valueQuantity": {"value": s["score"], "system": "http://unitsofmeasure.org", "code": "{score}"},
            "interpretation": [{"text": s["band"]}],
            "note": [{"text": s["interpretation"]}],
            "device": _ref(f"Device/{DEVICE_ID}"),
            "component": [
                {"code": {"text": c["name"]},
                 **({"valueInteger": int(c["points"])} if isinstance(c.get("points"), (int, float)) else
                    {"valueString": str(c.get("value"))})}
                for c in s.get("components", [])][:20],
        }
        if basis_refs:
            obs["derivedFrom"] = basis_refs
        add(obs)

    # Risk assessment
    ra: Dict[str, Any] = {
        "resourceType": "RiskAssessment", "status": "final", **ctx,
        "occurrenceDateTime": occurrence,
        "method": {"coding": [{"system": CS_METHOD, "code": "icu-mp-mortality",
                               "display": "ICU-MP calibrated mortality model",
                               "version": model["model_version"] if model else None}]},
        "code": {"text": "ICU mortality and deterioration risk"},
        "performer": _ref(f"Device/{DEVICE_ID}"),
        "basis": basis_refs,
        "prediction": [],
        "mitigation": " ".join(a["action"] for a in result.get("actions", [])[:3]) or None,
        "note": [{"text": result["summary"]},
                 {"text": "Decision support only. Not a substitute for clinical judgement."}],
    }
    if model:
        ra["prediction"].append({
            "outcome": {"text": "In-hospital mortality"},
            "probabilityDecimal": model["probability"],
            "qualitativeRisk": qualitative(model["probability"]),
            "rationale": "Top drivers: " + ", ".join(
                f"{d['label']} ({d['log_odds']:+.2f})" for d in model["drivers"][:4]),
        })
    ra["prediction"].append({"outcome": {"text": "Clinical deterioration (alert tier)"},
                             "qualitativeRisk": {"text": result["tier"]}})
    ra = {k: v for k, v in ra.items() if v not in (None, [], "")}
    ra_url = add(ra)

    # Flag + Task for pageable tiers
    if result["tier"] in ("urgent", "emergency"):
        reason = result["reasons"][0] if result["reasons"] else {"code": "unknown", "text": result["tier"]}
        add({"resourceType": "Flag", "status": "active",
             "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/flag-category",
                                       "code": "clinical", "display": "Clinical"}]}],
             "code": {"coding": [{"system": CS_ALERT, "code": reason["code"]}],
                      "text": f"ICU-MP {result['tier']}: {reason['text']}"},
             **ctx, "period": {"start": occurrence}, "author": _ref(f"Device/{DEVICE_ID}")})
        add({"resourceType": "Task", "status": "requested", "intent": "proposal",
             "priority": "stat" if result["tier"] == "emergency" else "urgent",
             "code": {"text": "Acknowledge ICU-MP alert and review patient"},
             "description": result["summary"], "focus": _ref(ra_url), "for": _ref(patient_ref),
             **({"encounter": _ref(encounter_ref)} if encounter_ref else {}),
             "authoredOn": occurrence, "requester": _ref(f"Device/{DEVICE_ID}")})

    # Provenance over everything created
    entries_targets = [_ref(e["fullUrl"]) for e in entries]
    add({"resourceType": "Provenance", "target": entries_targets, "recorded": _now(),
         "activity": {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/v3-DataOperation",
                                  "code": "CREATE"}]},
         "agent": [{"type": {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/provenance-participant-type",
                                         "code": "assembler"}]},
                    "who": {"reference": f"Device/{DEVICE_ID}",
                            "display": f"ICU-MP pipeline {result['pipeline_version']}, engine "
                                       f"{result['engine_version']}, model "
                                       f"{model['model_version'] if model else 'none'}"}}],
         "entity": [{"role": "source", "what": r} for r in basis_refs][:50]})
    return {"resourceType": "Bundle", "type": "transaction", "entry": entries}


def audit_event(*, action: str, subtype: str, who: str, what: Optional[str], outcome_ok: bool = True,
                detail: Optional[str] = None, recorded: Optional[str] = None) -> Dict[str, Any]:
    """FHIR AuditEvent (R4) for IF-12. action: C R U D E."""
    ev = {
        "resourceType": "AuditEvent",
        "type": {"system": "http://terminology.hl7.org/CodeSystem/audit-event-type", "code": "rest",
                 "display": "RESTful Operation"},
        "subtype": [{"system": "http://hl7.org/fhir/restful-interaction", "code": subtype}],
        "action": action, "recorded": recorded or _now(), "outcome": "0" if outcome_ok else "8",
        "agent": [{"who": {"display": who}, "requestor": True}],
        "source": {"observer": {"reference": f"Device/{DEVICE_ID}"}},
    }
    if what:
        ev["entity"] = [{"what": {"reference": what} if "/" in what else {"display": what}}]
    if detail:
        ev["outcomeDesc"] = detail
    return ev


def subscription(endpoint: str, secret: str, topic_url: str, filter_criteria: str) -> Dict[str, Any]:
    """R4 Subscription per the Subscriptions R5 Backport IG 1.1.0 (rest-hook, id-only)."""
    bp = "http://hl7.org/fhir/uv/subscriptions-backport/StructureDefinition"
    return {
        "resourceType": "Subscription",
        "meta": {"profile": [f"{bp}/backport-subscription"]},
        "status": "requested",
        "reason": "ICU-MP: rescore ICU patients when vital signs or labs are filed",
        "criteria": topic_url,
        "_criteria": {"extension": [{"url": f"{bp}/backport-filter-criteria", "valueString": filter_criteria}]},
        "channel": {
            "type": "rest-hook", "endpoint": endpoint,
            "payload": "application/fhir+json",
            "_payload": {"extension": [{"url": f"{bp}/backport-payload-content", "valueCode": "id-only"}]},
            "header": [f"Authorization: Bearer {secret}"],
        },
    }
