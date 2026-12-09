"""
Clinician-facing API: unit worklist, patient detail, alerts, stateless evaluation and the
model card. Every read of patient data is written to the audit log.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from api.risk import ClinicalSnapshot
from core.security import Principal, current_user, require

router = APIRouter()


def svc(request: Request):
    return request.app.state.icump


def _alert_out(a: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not a:
        return None
    return {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in a.items()}


def _stale(s, a: Optional[Dict[str, Any]], now: datetime) -> bool:
    """No new data for longer than vital signs stay valid: the last result no longer describes the patient."""
    return bool(a) and now - datetime.fromisoformat(a["as_of"]) > timedelta(hours=s.s.VITALS_STALE_HOURS)


@router.get("/patients")
def worklist(request: Request, user: Principal = Depends(require("user/RiskAssessment.r"))):
    """ICU census sorted by alert tier, then estimated mortality."""
    s = svc(request)
    rank = {"emergency": 3, "urgent": 2, "watch": 1, "none": 0}
    rows = []
    now = datetime.now(timezone.utc)
    since = now - timedelta(hours=12)
    for p in s.store.census():
        a = s.store.latest_assessment(p["key"])
        series = s.store.assessment_series(p["key"], since)
        rows.append({
            "key": p["key"], "name": p.get("display_name"), "unit": p.get("unit"), "bed": p.get("bed"),
            "sex": p.get("sex"), "birth_date": p.get("birth_date"),
            "tier": a["tier"] if a else "none", "mortality": a["mortality"] if a else None,
            "news2": a["news2"] if a else None, "sofa": a["sofa"] if a else None,
            "summary": a["summary"] if a else "No results yet", "as_of": a["as_of"] if a else None,
            "assessed": bool(a) and a["payload"].get("assessed", True), "stale": _stale(s, a, now),
            "trend": [{"t": x["as_of"], "news2": x["news2"], "mortality": x["mortality"]} for x in series][-24:],
            "alert": _alert_out(s.store.open_alert(p["key"])),
        })
    rows.sort(key=lambda r: (-rank.get(r["tier"], 0), -(r["mortality"] or 0)))
    s.store.audit(user.sub, "read-worklist", "census", detail={"patients": len(rows)})
    return {"patients": rows, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "alerts_visible": s.s.ALERTS_VISIBLE}


@router.get("/patients/{key}")
def patient_detail(key: str, request: Request, user: Principal = Depends(require("user/RiskAssessment.r"))):
    s = svc(request)
    p = s.store.patient(key)
    if not p:
        raise HTTPException(404, "unknown patient")
    a = s.store.latest_assessment(key)
    s.store.audit(user.sub, "read-patient", key)
    return {
        "patient": p,
        "latest": a["payload"] if a else None,
        "stale": _stale(s, a, datetime.now(timezone.utc)),
        "series": s.store.assessment_series(key, datetime.now(timezone.utc) - timedelta(hours=24)),
        "alerts": [_alert_out(x) for x in s.store.alerts(key=key, limit=20)],
    }


@router.post("/patients/{key}/rescore")
def rescore(key: str, request: Request, user: Principal = Depends(require("user/RiskAssessment.c"))):
    r = svc(request).rescore(key, actor=user.sub)
    if r is None:
        raise HTTPException(404, "unknown patient or no data")
    return {"tier": r["tier"], "summary": r["summary"]}


@router.get("/alerts")
def list_alerts(request: Request, status: Optional[str] = None,
                user: Principal = Depends(require("user/RiskAssessment.r"))):
    st = status.split(",") if status else None
    return {"alerts": [_alert_out(a) for a in svc(request).store.alerts(status=st)]}


@router.post("/alerts/{alert_id}/acknowledge")
def acknowledge(alert_id: str, request: Request, user: Principal = Depends(require("user/Task.u"))):
    a = svc(request).acknowledge(alert_id, user.sub)
    if not a:
        raise HTTPException(404, "unknown alert")
    return _alert_out(a)


class EvaluateRequest(BaseModel):
    snapshot: ClinicalSnapshot
    timepoints: Optional[List[Dict[str, Any]]] = Field(None, description="[{hours, snapshot}] for trends")


@router.post("/evaluate")
def evaluate(req: EvaluateRequest, request: Request, user: Principal = Depends(current_user)):
    """Stateless: full pipeline on a manually entered snapshot (bedside calculator)."""
    s = svc(request)
    out = s.evaluate_snapshot(req.snapshot.model_dump(exclude_none=True), req.timepoints)
    s.store.audit(user.sub, "evaluate-manual", "calculator", detail={"input_hash": out["input_hash"]})
    return out


@router.get("/model/card")
def model_card(request: Request):
    return svc(request).model.card()
