"""
Integration endpoints (see the interface catalogue in docs/architecture/index.html).

  POST /api/v1/hl7                    IF-04  one HL7 v2 message (text) -> ACK (same handler as MLLP)
  POST /api/v1/fhir/subscription      IF-05  Subscriptions Backport notification (rest-hook)
  GET  /api/v1/fhir/subscription      IF-05  the Subscription resource to create in the EHR
  POST /api/v1/fhir/ingest            IF-06  a Bundle for one patient -> stored and rescored
  POST /api/v1/fhir/evaluate          IF-09  a Bundle -> result + write-back preview (SMART app)
  GET  /api/v1/smart/config           IF-09  SMART client id + scopes for the web app's EHR launch
  GET  /.well-known/jwks.json         IF-06  public key for SMART Backend Services registration
"""

from __future__ import annotations

import hmac
import logging
from typing import Any, Dict

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse

from core.config import settings
from core.security import Principal, current_user, require
from fhir import client as fclient
from fhir import resources as fres

router = APIRouter()
wellknown = APIRouter()
log = logging.getLogger("icu_mp.integration")


def svc(request: Request):
    return request.app.state.icump


@router.post("/hl7", response_class=PlainTextResponse)
async def hl7_in(request: Request, user: Principal = Depends(require("system/Observation.c"))):
    raw = (await request.body()).decode("utf-8", errors="replace")
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(svc(request).ingest_hl7, raw, user.sub)


@router.get("/fhir/subscription")
def subscription_template():
    """The R4 backport Subscription the EHR administrator creates (IF-05)."""
    return fres.subscription(
        endpoint=f"{settings.PUBLIC_BASE_URL}/api/v1/fhir/subscription",
        secret="<SUBSCRIPTION_SECRET>", topic_url=settings.SUBSCRIPTION_TOPIC_URL,
        filter_criteria="Observation?category=vital-signs,laboratory")


@router.post("/fhir/subscription")
async def subscription_notification(request: Request, background: BackgroundTasks):
    """Receive an id-only notification Bundle; fetch the patient's data and rescore."""
    auth = request.headers.get("authorization", "")
    if not hmac.compare_digest(auth, f"Bearer {settings.SUBSCRIPTION_SECRET}"):
        raise HTTPException(401, "bad subscription credential")
    bundle: Dict[str, Any] = await request.json()
    entries = bundle.get("entry") or []
    status = (entries[0].get("resource") if entries else {}) or {}
    ntype = next((p.get("valueCode") for p in status.get("parameter", []) if p.get("name") == "type"), None)
    if ntype in ("handshake", "heartbeat"):
        return {"ok": True, "type": ntype}
    refs = [e.get("fullUrl") for e in entries[1:] if e.get("fullUrl")]
    for param in status.get("parameter", []):
        if param.get("name") == "notification-event":
            for part in param.get("part", []):
                if part.get("name") == "focus":
                    refs.append((part.get("valueReference") or {}).get("reference"))
    refs = [r for r in refs if r]
    s = svc(request)
    if not getattr(request.app.state, "fhir", None):
        s.store.to_review("fhir-subscription", "notification received but FHIR_BASE_URL not configured", str(bundle))
        return {"ok": True, "queued": 0}
    background.add_task(_fetch_and_rescore, request.app, refs)
    return {"ok": True, "queued": len(refs)}


async def _fetch_and_rescore(app, refs):
    fc: fclient.FhirClient = app.state.fhir
    s = app.state.icump
    from starlette.concurrency import run_in_threadpool
    done = set()
    for ref in refs:
        try:
            ref = ref.split("/fhir/")[-1] if "/fhir/" in ref else ref
            obs = await fc.read("/".join(ref.split("/")[-2:]))
            pid = (obs.get("subject") or {}).get("reference", "")
            if not pid.startswith("Patient/") or pid in done:
                continue
            done.add(pid)
            ctx = await fc.patient_context(pid)
            await run_in_threadpool(s.ingest_fhir, ctx, "ehr-subscription")
        except Exception as e:  # never lose a notification silently
            log.warning("subscription fetch failed for %s: %s", ref, e)
            s.store.to_review("fhir-subscription", f"fetch failed: {e}", ref)


@router.post("/fhir/ingest")
def fhir_ingest(bundle: Dict[str, Any], request: Request,
                user: Principal = Depends(require("system/Observation.c"))):
    key = svc(request).ingest_fhir([bundle], actor=user.sub)
    if not key:
        raise HTTPException(422, "Bundle must contain a Patient resource")
    return {"patient_key": key, "latest": svc(request).store.latest_assessment(key)["summary"]}


@router.post("/fhir/evaluate")
def fhir_evaluate(bundle: Dict[str, Any], request: Request, user: Principal = Depends(current_user)):
    """Stateless evaluation of a FHIR Bundle (used by the SMART app and CDS Hooks)."""
    s = svc(request)
    out = s.evaluate_resources(bundle)
    s.store.audit(user.sub, "evaluate-fhir", "bundle", detail={"input_hash": out["input_hash"]})
    return out


@router.get("/smart/config")
def smart_config():
    """Public SMART client settings for the web app's EHR launch (no secrets: PKCE public client)."""
    return {"client_id": settings.SMART_CLIENT_ID, "scope": settings.SMART_SCOPES}


@wellknown.get("/.well-known/jwks.json")
def jwks():
    return fclient.public_jwks(settings.FHIR_PRIVATE_KEY_PATH, settings.FHIR_KEY_ID)
