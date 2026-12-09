"""
CDS Hooks 2.0.1 service (IF-08).

  GET  /cds-services                                   discovery
  POST /cds-services/icu-mp-deterioration              patient-view hook -> cards
  POST /cds-services/icu-mp-deterioration/feedback     card accepted / overridden

The EHR sends prefetch (Patient, recent vital-sign and lab Observations, active
Conditions, MedicationAdministrations). If prefetch is missing and the request carries
fhirServer + fhirAuthorization, the service fetches the data itself with that token.
Cards link to the ICU-MP SMART app; override reasons feed the governance report.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, List

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request

from core.config import settings
from core.security import verify_cds_client

router = APIRouter()
SERVICE_ID = "icu-mp-deterioration"

PREFETCH = {
    "patient": "Patient/{{context.patientId}}",
    "vitals": "Observation?patient={{context.patientId}}&category=vital-signs&_sort=-date&_count=300",
    "labs": "Observation?patient={{context.patientId}}&category=laboratory&_sort=-date&_count=300",
    "conditions": "Condition?patient={{context.patientId}}&clinical-status=active",
    "meds": "MedicationAdministration?patient={{context.patientId}}&_sort=-effective-time&_count=50",
}

OVERRIDE_REASONS = [
    ("already-aware", "Already aware; plan in place"),
    ("data-error", "Inputs are wrong or out of date"),
    ("goals-of-care", "Consistent with agreed goals of care"),
    ("not-clinically-relevant", "Not clinically relevant for this patient"),
]
CS_OVERRIDE = "https://icu-mp.org/fhir/CodeSystem/icu-mp-override-reason"

_INDICATOR = {"none": "info", "watch": "info", "urgent": "warning", "emergency": "critical"}


@router.get("/cds-services")
def discovery():
    return {"services": [{
        "hook": "patient-view",
        "id": SERVICE_ID,
        "title": "ICU-MP mortality & deterioration risk",
        "description": "Published ICU scores, trends and a calibrated mortality estimate for adult ICU patients, "
                       "with the drivers and cited guideline actions. Decision support only.",
        "prefetch": PREFETCH,
        "usageRequirements": "Enable for adult ICU units only. Requires vital-sign and laboratory Observations "
                             "(US Core).",
    }]}


async def _fetch(fhir_server: str, token: str, patient_id: str) -> List[Dict[str, Any]]:
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/fhir+json"}
    out: List[Dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=10) as c:
        for tmpl in PREFETCH.values():
            r = await c.get(f"{fhir_server.rstrip('/')}/{tmpl.replace('{{context.patientId}}', patient_id)}",
                            headers=headers)
            r.raise_for_status()
            out.append(r.json())
    return out


def cards_for(result: Dict[str, Any], patient_id: str, launch_url: str) -> List[Dict[str, Any]]:
    tier = result["tier"]
    model = result.get("model") or {}
    lines = [f"**{result['summary']}**", ""]
    if model:
        lines.append(f"Estimated in-hospital mortality **{model['probability']:.0%}** "
                     f"(model {model['model_version']}; {int(model['completeness'] * 100)} % of inputs present).")
        drv = [f"{d['label']} ({d['log_odds']:+.2f})" for d in model["drivers"][:4]]
        if drv:
            lines.append("Drivers (log-odds): " + ", ".join(drv) + ".")
    for a in result.get("actions", [])[:3]:
        lines.append(f"- *{a['title']}:* {a['action']} — {a['source']}")
    missing = (result.get("quality") or {}).get("missing") or []
    if missing:
        lines.append(f"\nNot available: {', '.join(missing)}.")
    lines.append("\n_Decision support only — does not replace clinical judgement._")
    card = {
        "uuid": str(uuid.uuid4()),
        "summary": result["summary"][:140],
        "indicator": _INDICATOR[tier],
        "detail": "\n".join(lines),
        "source": {"label": "ICU-MP", "url": f"{settings.APP_BASE_URL}/governance",
                   "topic": {"system": "https://icu-mp.org/fhir/CodeSystem/icu-mp-card", "code": tier}},
        "links": [{"label": "Open ICU-MP", "url": launch_url, "type": "smart",
                   "appContext": f"patient={patient_id}"}],
    }
    if tier in ("urgent", "emergency"):
        card["overrideReasons"] = [{"code": c, "system": CS_OVERRIDE, "display": d} for c, d in OVERRIDE_REASONS]
    return [card]


@router.post(f"/cds-services/{SERVICE_ID}")
async def patient_view(request: Request, ehr: str = Depends(verify_cds_client)):
    body = await request.json()
    if body.get("hook") != "patient-view":
        raise HTTPException(400, "this service answers patient-view")
    ctx = body.get("context") or {}
    pid = ctx.get("patientId")
    if not pid:
        raise HTTPException(400, "context.patientId required")
    prefetch = body.get("prefetch") or {}
    resources: List[Any] = [v for v in prefetch.values() if v]
    if not prefetch.get("vitals") and body.get("fhirServer") and body.get("fhirAuthorization"):
        resources = await _fetch(body["fhirServer"], body["fhirAuthorization"]["access_token"], pid)
    if not resources:
        raise HTTPException(412, "prefetch or fhirServer + fhirAuthorization required")
    s = request.app.state.icump
    from starlette.concurrency import run_in_threadpool
    result = await run_in_threadpool(s.evaluate_resources, resources, f"Patient/{pid}")
    s.store.audit(f"cds:{ehr}:{ctx.get('userId', '?')}", "cds-patient-view", f"Patient/{pid}",
                  detail={"hookInstance": body.get("hookInstance"), "tier": result["tier"],
                          "shown": s.s.ALERTS_VISIBLE})
    if not s.s.ALERTS_VISIBLE:  # silent period: scored and recorded, shown to no one
        return {"cards": []}
    if result["tier"] == "none" and not result.get("model"):
        return {"cards": []}
    return {"cards": cards_for(result, pid, f"{settings.APP_BASE_URL}/launch")}


@router.post(f"/cds-services/{SERVICE_ID}/feedback")
async def feedback(request: Request, ehr: str = Depends(verify_cds_client)):
    body = await request.json()
    s = request.app.state.icump
    for fb in body.get("feedback", []):
        reason = ((fb.get("overrideReason") or {}).get("reason") or {}).get("code", "")
        s.store.add_feedback(fb.get("card", ""), fb.get("outcome", ""), reason, fb)
        s.store.audit(f"cds:{ehr}", "cds-feedback", fb.get("card", ""),
                      detail={"outcome": fb.get("outcome"), "reason": reason})
    return {}
