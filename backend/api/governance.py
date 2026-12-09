"""
Governance API — what the AI governance committee and the clinical safety officer review.

  GET  /api/v1/governance/summary        versions, configuration, counts
  GET  /api/v1/governance/monitoring     alert burden, tier mix, input missingness, drift,
                                         shadow-model agreement, calibration on known outcomes
  POST /api/v1/governance/outcomes       discharge outcomes (from the nightly Bulk export, IF-11)
  GET  /api/v1/governance/audit          latest audit rows
  GET  /api/v1/governance/audit/verify   hash-chain integrity check
  GET  /api/v1/governance/review-queue   messages that could not be processed
"""

from __future__ import annotations

import json
import math
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Dict, List

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from core.security import Principal, require
from fhir import resources as fres
from services import guidelines, pipeline, validation_metrics as vm

router = APIRouter()


def svc(request: Request):
    return request.app.state.icump


@router.get("/summary")
def summary(request: Request, user: Principal = Depends(require("user/RiskAssessment.r"))):
    s = svc(request)
    return {
        "versions": {"pipeline": pipeline.PIPELINE_VERSION, "model": s.model.version,
                     "model_sha256": s.model.sha256, "guideline_library": guidelines.LIBRARY_VERSION,
                     "challenger": s.challenger.version if s.challenger else None},
        "policy": s.policy.__dict__,
        "alerts_visible": s.s.ALERTS_VISIBLE,
        "auth_mode": s.s.AUTH_MODE,
        "demo_mode": s.s.DEMO_MODE,
        "fhir_write_back": bool(s.s.FHIR_WRITE_BACK and s.s.FHIR_BASE_URL),
        "counts": s.store.counts(),
        "model_notes": s.model.artifact.get("notes", []),
    }


def _psi(a: List[float], b: List[float], bins: int = 10) -> float | None:
    """Population stability index of a vs reference b on [0, 1]."""
    if len(a) < 20 or len(b) < 20:
        return None
    edges = [i / bins for i in range(bins + 1)]

    def dist(x):
        c = [0] * bins
        for v in x:
            c[min(int(v * bins), bins - 1)] += 1
        return [(n + 0.5) / (len(x) + 0.5 * bins) for n in c]

    pa, pb = dist(a), dist(b)
    return round(sum((x - y) * math.log(x / y) for x, y in zip(pa, pb)), 4)


@router.get("/monitoring")
def monitoring(request: Request, user: Principal = Depends(require("user/RiskAssessment.r"))):
    s = svc(request)
    now = datetime.now(timezone.utc)
    rows = s.store.all_assessments(now - timedelta(days=8))
    recent = [r for r in rows if r["as_of"] >= (now - timedelta(days=1)).isoformat()]
    baseline = [r for r in rows if r["as_of"] < (now - timedelta(days=1)).isoformat()]

    tiers = Counter(r["tier"] for r in recent)
    missing = Counter()
    for r in recent:
        for m in (json.loads(r["payload"]).get("model") or {}).get("missing", []):
            missing[m] += 1
    alerts = s.store.alerts(limit=5000)
    alerts_24h = [a for a in alerts if a["created_at"] and a["created_at"] >= now - timedelta(days=1)]
    patients = max(1, s.store.counts()["patients_active"])
    acked = [a for a in alerts_24h if a.get("acknowledged_at")]
    ack_min = sorted((a["acknowledged_at"] - a["created_at"]).total_seconds() / 60 for a in acked)

    shadow = [(r["mortality"], r["shadow_mortality"]) for r in recent if r["shadow_mortality"] is not None]
    outcomes = s.store.outcomes()
    last_by_patient: Dict[str, float] = {}
    for r in sorted(rows, key=lambda r: r["as_of"]):
        if r["mortality"] is not None:
            last_by_patient[r["patient_key"]] = r["mortality"]
    paired = [(last_by_patient[k], y) for k, y in outcomes.items() if k in last_by_patient]
    perf = None
    if paired:
        p, y = [x[0] for x in paired], [x[1] for x in paired]
        perf = {"n": len(paired), "events": sum(y), "auroc": vm.auroc(p, y),
                "brier": vm.brier_score(p, y), "calibration": vm.calibration_table(p, y, bins=5)}

    return {
        "window": "last 24 h (drift reference: the 7 days before)",
        "assessments_24h": len(recent),
        "tier_mix_24h": dict(tiers),
        "alerts_24h": len(alerts_24h),
        "alerts_per_patient_day": round(len(alerts_24h) / patients, 3),
        "median_minutes_to_acknowledge": round(ack_min[len(ack_min) // 2], 1) if ack_min else None,
        "input_missing_rate_24h": {k: round(v / max(1, len(recent)), 3) for k, v in missing.most_common()},
        "mortality_psi_vs_prior_7d": _psi([r["mortality"] for r in recent if r["mortality"] is not None],
                                          [r["mortality"] for r in baseline if r["mortality"] is not None]),
        "shadow": {"n": len(shadow), "mean_abs_difference": round(sum(abs(a - b) for a, b in shadow) / len(shadow), 4)}
        if shadow else None,
        "performance_on_known_outcomes": perf,
    }


class Outcome(BaseModel):
    patient_key: str
    died: bool


@router.post("/outcomes")
def outcomes(items: List[Outcome], request: Request, user: Principal = Depends(require("system/Observation.c"))):
    s = svc(request)
    for o in items:
        s.store.record_outcome(o.patient_key, o.died, user.sub)
    s.store.audit(user.sub, "outcomes-ingest", "bulk", detail={"n": len(items)})
    return {"recorded": len(items)}


@router.get("/audit")
def audit(request: Request, n: int = 100, user: Principal = Depends(require("user/AuditEvent.r"))):
    return {"rows": svc(request).store.audit_tail(min(n, 1000))}


_ACTION = (("read", "R", "read"), ("evaluate", "E", "operation"), ("cds", "E", "operation"),
           ("score", "C", "create"), ("ingest", "C", "create"), ("alert-raise", "C", "create"),
           ("alert", "U", "update"), ("census", "U", "update"), ("outcome", "C", "create"))


@router.get("/audit/fhir")
def audit_fhir(request: Request, n: int = 100, user: Principal = Depends(require("user/AuditEvent.r"))):
    """The audit trail as FHIR AuditEvents (IF-12), newest first, each carrying its chain hash."""
    out = []
    for r in svc(request).store.audit_tail(min(n, 1000)):
        action, subtype = next(((a, st) for p, a, st in _ACTION if r["action"].startswith(p)), ("E", "operation"))
        ev = fres.audit_event(action=action, subtype=subtype, who=r["actor"], what=r["entity"] or None,
                              outcome_ok=r["outcome"] == "ok", detail=r["action"], recorded=r["ts"])
        ev["id"] = str(r["seq"])
        ev.setdefault("entity", [{"what": {"display": "ICU-MP"}}])[0]["detail"] = [
            {"type": "icu-mp-chain-hash", "valueString": r["hash"]}, {"type": "icu-mp-detail", "valueString": r["detail"]}]
        out.append({"resource": ev})
    return {"resourceType": "Bundle", "type": "searchset", "total": len(out), "entry": out}


@router.get("/audit/verify")
def audit_verify(request: Request, user: Principal = Depends(require("user/AuditEvent.r"))):
    return svc(request).store.verify_audit()


@router.get("/review-queue")
def review_queue(request: Request, user: Principal = Depends(require("user/AuditEvent.r"))):
    return {"items": svc(request).store.review_items()}
