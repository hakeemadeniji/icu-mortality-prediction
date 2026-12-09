"""
ICU-MP 2.0 — ICU mortality & deterioration risk module (FastAPI application).

Run (development):
    venv/Scripts/python.exe -m uvicorn main:app --host 127.0.0.1 --port 8054

Background workers started here:
  delivery    drains the outbox: PCD-04 alerts (MLLP or file drop), FHIR write-back
  escalation  every 30 s, climbs unacknowledged alerts up the escalation chain
  retention   hourly, prunes measurements older than OBSERVATION_RETENTION_HOURS
  mllp        IF-04 listener when HL7_MLLP_PORT is set
"""

from __future__ import annotations

import asyncio
import json
import logging
import logging.handlers
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from starlette.concurrency import run_in_threadpool

from api import cds_hooks, clinical, governance, integration, risk
from core.config import settings
from fhir.client import FhirClient
from hl7v2 import mllp
from services import pipeline
from services.icump import IcuMp, write_outbound_file

logging.basicConfig(level=settings.LOG_LEVEL, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("icu_mp")
STARTED = time.time()


FHIR_MAX_ATTEMPTS = 12  # then the write-back goes to the review queue; alarms are never given up


def _backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(300, 5 * 2 ** min(attempts, 6)))


async def _deliver(app: FastAPI, kind: str, item: dict, row_id: int) -> None:
    if kind == "pcd04":
        if settings.ACM_MLLP_HOST:
            reply = await mllp.send(settings.ACM_MLLP_HOST, settings.ACM_MLLP_PORT, item["message"])
            if "MSA|AA" not in reply and "MSA|CA" not in reply:
                raise RuntimeError(f"ACM did not accept the alert: {reply[:200]!r}")
        else:
            # one file per outbox row: names never collide, so no message is overwritten
            write_outbound_file(settings.ACM_OUTBOUND_DIR, f"{row_id:010d}-{item['alert']}.hl7", item["message"])
    elif kind == "fhir":
        if not app.state.fhir:
            raise RuntimeError("FHIR_BASE_URL is not configured")
        await app.state.fhir.transaction(item["bundle"])
    else:
        raise ValueError(f"unknown outbox kind {kind!r}")


async def drain_outbox(app: FastAPI) -> int:
    """Deliver every due message once; alarms first. Returns the number delivered."""
    s: IcuMp = app.state.icump
    sent = 0
    for row in await run_in_threadpool(s.store.outbox_due, datetime.now(timezone.utc)):
        try:
            await _deliver(app, row["kind"], row["payload"], row["id"])
        except Exception as e:
            app.state.delivered["failures"] += 1
            if row["kind"] == "fhir" and row["attempts"] + 1 >= FHIR_MAX_ATTEMPTS:
                log.error("write-back abandoned after %d attempts: %s", row["attempts"] + 1, e)
                await run_in_threadpool(s.store.outbox_done, row["id"], "failed", str(e))
                await run_in_threadpool(s.store.to_review, "fhir-writeback",
                                        f"gave up after {row['attempts'] + 1} attempts: {e}",
                                        json.dumps(row["payload"])[:20000])
            else:
                log.warning("%s delivery failed (attempt %d): %s", row["kind"], row["attempts"] + 1, e)
                await run_in_threadpool(s.store.outbox_retry, row["id"], str(e),
                                        datetime.now(timezone.utc) + _backoff(row["attempts"]))
            continue
        await run_in_threadpool(s.store.outbox_done, row["id"])
        app.state.delivered[row["kind"]] += 1
        sent += 1
    return sent


async def _delivery(app: FastAPI):
    while True:
        try:
            await drain_outbox(app)
        except Exception as e:  # the database itself is unavailable: keep trying
            log.warning("outbox drain failed: %s", e)
        await asyncio.sleep(1)


async def _escalation(app: FastAPI):
    while True:
        await asyncio.sleep(30)
        try:
            await run_in_threadpool(app.state.icump.escalation_sweep)
        except Exception as e:
            log.warning("escalation sweep failed: %s", e)


async def _retention(app: FastAPI):
    while True:
        try:
            cutoff = datetime.now(timezone.utc) - timedelta(hours=settings.OBSERVATION_RETENTION_HOURS)
            await run_in_threadpool(app.state.icump.store.prune, cutoff)
        except Exception as e:
            log.warning("retention prune failed: %s", e)
        await asyncio.sleep(3600)


async def _demo_feed(app: FastAPI):
    """Demo only: replace the synthetic census once its readings are too old to count as current."""
    from services import demo
    while True:
        await asyncio.sleep(900)
        try:
            await run_in_threadpool(demo.refresh, app.state.icump)
        except Exception as e:
            log.warning("demo refresh failed: %s", e)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.AUTH_MODE == "dev":
        log.warning("AUTH_MODE=dev: authentication is OFF. Never expose this instance to a network.")
    if settings.AUDIT_SYSLOG_HOST:  # IF-12: forward every audit entry to the hospital SIEM
        host, _, port = settings.AUDIT_SYSLOG_HOST.partition(":")
        handler = logging.handlers.SysLogHandler(address=(host, int(port or 514)))
        handler.setFormatter(logging.Formatter("icu-mp: %(message)s"))
        logging.getLogger("icump.audit").addHandler(handler)
    problems = settings.deployment_problems()
    app.state.icump = IcuMp(settings)
    training = app.state.icump.model.artifact.get("training", {})
    if settings.AUTH_MODE != "dev" and training.get("synthetic"):
        problems.append("the loaded model was trained on synthetic data; deploy a locally validated artifact")
    elif settings.AUTH_MODE != "dev" and training.get("site_validated") is False:
        problems.append("the loaded model was trained on public demo data and has not been validated at this site; "
                        "deploy a locally validated artifact")
    if problems:
        raise RuntimeError("ICU-MP refuses to start: " + "; ".join(problems))
    app.state.delivered = {"pcd04": 0, "fhir": 0, "failures": 0}
    app.state.fhir = FhirClient(settings.FHIR_BASE_URL, client_id=settings.FHIR_CLIENT_ID,
                                private_key_path=settings.FHIR_PRIVATE_KEY_PATH, kid=settings.FHIR_KEY_ID,
                                scopes=settings.FHIR_SCOPES) if settings.FHIR_BASE_URL else None
    loops = [_delivery, _escalation, _retention]
    if settings.DEMO_MODE:
        from services import demo
        acks = await run_in_threadpool(demo.refresh, app.state.icump)
        log.info("demo census %s", f"seeded ({acks})" if acks else "is current")
        loops.append(_demo_feed)
    tasks = [asyncio.create_task(f(app)) for f in loops]
    server = None
    if settings.HL7_MLLP_PORT:
        async def handle(raw: str) -> str:
            return await run_in_threadpool(app.state.icump.ingest_hl7, raw)
        server = await mllp.serve(handle, settings.HOST, settings.HL7_MLLP_PORT,
                                  settings.HL7_TLS_CERT, settings.HL7_TLS_KEY)
    yield
    for t in tasks:
        t.cancel()
    if server:
        server.close()
    if app.state.fhir:
        await app.state.fhir.close()
    app.state.icump.store.close()


app = FastAPI(
    title="ICU-MP 2.0",
    description="ICU mortality & deterioration risk module: published scores, a calibrated transparent model, "
                "FHIR R4 / HL7 v2 / CDS Hooks / SMART integration. Decision support only.",
    version=pipeline.PIPELINE_VERSION,
    lifespan=lifespan,
)
app.add_middleware(CORSMiddleware, allow_origins=settings.ALLOWED_ORIGINS, allow_credentials=True,
                   allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type"])

app.include_router(clinical.router, prefix="/api/v1", tags=["clinical"])
app.include_router(risk.router, prefix="/api/v1/risk", tags=["scores"])
app.include_router(integration.router, prefix="/api/v1", tags=["integration"])
app.include_router(integration.wellknown, tags=["integration"])
app.include_router(governance.router, prefix="/api/v1/governance", tags=["governance"])
app.include_router(cds_hooks.router, tags=["cds-hooks"])


@app.get("/health")
def health():
    s: IcuMp = app.state.icump
    return {"status": "ok", "version": pipeline.PIPELINE_VERSION, "model": s.model.version,
            "model_sha256": s.model.sha256, "uptime_s": int(time.time() - STARTED),
            "outbox": len(s.outbox), "fhir_configured": app.state.fhir is not None}


@app.get("/metrics", response_class=PlainTextResponse)
def metrics():
    """Prometheus text exposition."""
    s: IcuMp = app.state.icump
    c = s.store.counts()
    d = app.state.delivered
    lines = [
        "# TYPE icump_patients_active gauge", f"icump_patients_active {c['patients_active']}",
        "# TYPE icump_assessments_total counter", f"icump_assessments_total {c['assessments']}",
        "# TYPE icump_alerts_open gauge", f"icump_alerts_open {c['alerts_open']}",
        "# TYPE icump_review_queue gauge", f"icump_review_queue {c['review_queue']}",
        "# TYPE icump_outbox_depth gauge", f"icump_outbox_depth {len(s.outbox)}",
        "# TYPE icump_delivered_total counter",
        f'icump_delivered_total{{channel="pcd04"}} {d["pcd04"]}',
        f'icump_delivered_total{{channel="fhir"}} {d["fhir"]}',
        "# TYPE icump_delivery_failures_total counter", f"icump_delivery_failures_total {d['failures']}",
    ]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host=settings.HOST, port=settings.PORT)


# --- clinician web app (static build of frontend/, same origin as the API) -------------------
WEB = Path(settings.WEB_DIST)
NOT_SPA = ("api/", "cds-services", ".well-known/", "docs", "redoc", "openapi.json", "health", "metrics")


def spa_headers() -> dict:
    # The SMART app reads FHIR directly from the EHR, hence https: in connect-src. A plain-http EHR
    # is accepted only on this machine and only in development mode (the local sandbox).
    connect = "'self' https:" + (" http://localhost:* http://127.0.0.1:*" if settings.AUTH_MODE == "dev" else "")
    return {
        "Content-Security-Policy": ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                                    f"connect-src {connect}; frame-ancestors {settings.FRAME_ANCESTORS}; "
                                    "base-uri 'none'; form-action 'self'; object-src 'none'"),
        "Referrer-Policy": "no-referrer",
    }


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    return response


@app.get("/{path:path}", include_in_schema=False)
def web_app(path: str):
    """Serve built assets, and index.html for the app's own routes (/, /patient/…, /launch, /app…)."""
    if path.startswith(NOT_SPA) or not (WEB / "index.html").is_file():
        raise HTTPException(404)
    f = (WEB / path).resolve()
    if path and f.is_file() and f.is_relative_to(WEB.resolve()):
        headers = {"Cache-Control": "public, max-age=31536000, immutable"} if path.startswith("assets/") else {}
        return FileResponse(f, headers=headers)
    if path.startswith("assets/"):
        raise HTTPException(404)  # a missing build file, not an app route
    return FileResponse(WEB / "index.html", headers={**spa_headers(), "Cache-Control": "no-cache"})

