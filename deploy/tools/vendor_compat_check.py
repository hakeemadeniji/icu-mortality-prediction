#!/usr/bin/env python3
"""Unauthenticated vendor-EHR compatibility check (Oracle Health open sandbox, Epic public documents).

    python deploy/tools/vendor_compat_check.py [--patients 12742400 12724065] [--window-days 90] [--skip-data]

Run it with the backend's Python environment (it imports backend/fhir and backend/services and needs
only what the backend already needs: httpx, fastapi, pydantic). It only READS from the vendors' public
endpoints, sends a generic User-Agent, and needs no account, no client ID and no credentials.

What it checks
  1. Discovery documents and CapabilityStatements: are the things ICU-MP's SMART app assumes
     (EHR launch, public client, PKCE S256, authorization_code, launch/openid/fhirUser scopes,
     the resource scopes it requests, CORS for a browser client) actually published?
  2. Data path, Oracle Health open sandbox only (Epic has no open data): the same searches as
     FhirClient.patient_context -> the same mapping code -> the real POST /api/v1/fhir/evaluate
     (in process, throw-away database), for a few fictional test patients.

What it cannot check: the authenticated SMART launch (needs a registered app) and any real hospital.
See docs/VENDOR_EHR.md.

Exit code: 0 = every check passed (WARN lines are findings, not failures); 1 = at least one FAIL,
including an unreachable sandbox. Do NOT make this a required CI step: it depends on third-party
servers that are sometimes down.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

BACKEND = Path(__file__).resolve().parents[2] / "backend"
sys.path.insert(0, str(BACKEND))

import httpx  # noqa: E402

TENANT = "ec2458f2-1e24-41c8-b71b-0e701af7583d"          # Oracle Health's public sandbox tenant
ORACLE_OPEN = f"https://fhir-open.cerner.com/r4/{TENANT}"
ORACLE_SECURED = f"https://fhir-ehr-code.cerner.com/r4/{TENANT}"   # provider (clinician) persona
EPIC = "https://fhir.epic.com/interconnect-fhir-oauth/api/FHIR/R4"
UA = "icump-vendor-compat-check/1.0"
ORIGIN = "https://icump.example.org"                       # placeholder origin for the CORS preflight
# Fictional sandbox test patients (Oracle Health's published test patients); read-only.
DEFAULT_PATIENTS = ["12742400", "12724065", "12724066"]

counts = {"PASS": 0, "WARN": 0, "FAIL": 0, "INFO": 0}


def say(level: str, msg: str) -> None:
    counts[level] += 1
    print(f"  [{level}] {msg}", flush=True)


def get(http: httpx.Client, url: str, **kw) -> Optional[httpx.Response]:
    try:
        return http.get(url, **kw)
    except httpx.HTTPError as e:
        say("FAIL", f"{url} unreachable: {type(e).__name__} {e}")
        return None


def app_scopes() -> List[str]:
    from core.config import settings
    return settings.SMART_SCOPES.split()


def check_discovery(http: httpx.Client, name: str, base: str) -> Optional[Dict[str, Any]]:
    print(f"\n{name}: {base}/.well-known/smart-configuration", flush=True)
    r = get(http, f"{base}/.well-known/smart-configuration", headers={"Accept": "application/json"})
    if r is None:
        return None
    if r.status_code != 200:
        say("FAIL", f"HTTP {r.status_code}")
        return None
    d = r.json()
    caps, scopes = set(d.get("capabilities", [])), set(d.get("scopes_supported", []))
    for label, ok in [
        ("capability launch-ehr", "launch-ehr" in caps),
        ("capability client-public", "client-public" in caps),
        ("PKCE S256 in code_challenge_methods_supported", "S256" in d.get("code_challenge_methods_supported", [])),
        ("grant type authorization_code", "authorization_code" in d.get("grant_types_supported", [])),
        ("scope launch", "launch" in scopes), ("scope openid", "openid" in scopes),
        ("scope fhirUser", "fhirUser" in scopes),
        ("authorization_endpoint and token_endpoint", bool(d.get("authorization_endpoint") and d.get("token_endpoint")))]:
        say("PASS" if ok else "FAIL", label)
    say("PASS" if {"permission-v2"} <= caps else "WARN", "capability permission-v2 (SMART v2 scope syntax)")
    say("INFO", f"capability context-ehr-patient={'context-ehr-patient' in caps}, "
                f"context-ehr-encounter={'context-ehr-encounter' in caps}, permission-offline={'permission-offline' in caps}")
    resource_scopes = {s for s in scopes if "/" in s}
    if not resource_scopes:
        say("INFO", "scopes_supported lists no resource scopes; the requested ones cannot be checked here")
    else:
        for sc in app_scopes():
            if "/" not in sc:
                continue
            base_sc = sc.rsplit(".", 1)[0]
            if sc in scopes:
                say("PASS", f"requested scope {sc} is listed")
            elif f"{base_sc}.read" in scopes:
                say("WARN", f"requested scope {sc} is NOT listed; {base_sc}.read is "
                            "(the web app asks for it instead: adaptScopes in frontend/src/lib/smart.ts)")
            else:
                say("FAIL", f"requested scope {sc} is not listed, and neither is {base_sc}.read")
    return d


def check_cors(http: httpx.Client, name: str, url: str, method: str = "POST") -> None:
    try:
        r = http.options(url, headers={"Origin": ORIGIN, "Access-Control-Request-Method": method,
                                       "Access-Control-Request-Headers": "content-type,authorization"})
    except httpx.HTTPError as e:
        say("FAIL", f"{name} CORS preflight unreachable: {e}")
        return
    allow = r.headers.get("access-control-allow-origin", "")
    ok = r.status_code < 300 and allow in ("*", ORIGIN)
    say("PASS" if ok else "FAIL", f"{name} CORS preflight from a foreign origin: HTTP {r.status_code}, "
                                  f"Allow-Origin={allow or '-'}")


def check_capability_statement(http: httpx.Client, name: str, base: str) -> None:
    print(f"\n{name}: {base}/metadata", flush=True)
    r = get(http, f"{base}/metadata", headers={"Accept": "application/fhir+json"})
    if r is None or r.status_code != 200:
        if r is not None:
            say("FAIL", f"HTTP {r.status_code}")
        return
    cs = r.json()
    say("PASS" if cs.get("fhirVersion", "").startswith("4.0") else "FAIL", f"fhirVersion {cs.get('fhirVersion')}")
    res = {x["type"]: x for x in cs["rest"][0]["resource"]}
    for rtype, params in {"Observation": {"patient", "category", "date", "_count"},
                          "Condition": {"patient", "clinical-status"},
                          "MedicationAdministration": {"patient", "effective-time"},
                          "Patient": set(), "Encounter": set()}.items():
        if rtype not in res:
            say("FAIL", f"{rtype} not in the CapabilityStatement")
            continue
        have = {p["name"] for p in res[rtype].get("searchParam", [])}
        miss = params - have
        say("PASS" if not miss else "FAIL", f"{rtype} search params {sorted(params)}" + (f" missing {sorted(miss)}" if miss else ""))


async def check_data(patients: List[str], window_days: int, max_pages: int) -> None:
    print(f"\nOracle Health open sandbox data path (window {window_days} days, <= {max_pages} pages per search)", flush=True)
    os.environ.setdefault("DEMO_MODE", "false")
    os.environ.setdefault("AUTH_MODE", "dev")
    os.environ["DATABASE_URL"] = f"sqlite:///{(Path(tempfile.mkdtemp()) / 'check.db').as_posix()}"
    from fastapi.testclient import TestClient
    import main
    logging.getLogger("httpx").setLevel(logging.WARNING)   # one line per request is too noisy here
    from fhir import mapping
    from fhir.client import FhirClient

    total_mapped = 0
    with TestClient(main.app) as app:
        svc = app.app.state.icump
        fc = FhirClient(ORACLE_OPEN, timeout=45.0)
        fc.http.headers["User-Agent"] = UA
        try:
            for pid in patients:
                print(f"\n  patient {pid}", flush=True)
                try:
                    res = await fc.patient_context(pid, hours=24 * window_days, max_pages=max_pages)
                except Exception as e:     # noqa: BLE001 - report and continue with the next patient
                    say("FAIL", f"reading failed: {type(e).__name__} {e}")
                    continue
                kinds: Dict[str, int] = {}
                for x in res:
                    kinds[x["resourceType"]] = kinds.get(x["resourceType"], 0) + 1
                say("INFO", f"read {kinds}")
                m = mapping.snapshot_from_bundle(res)
                q = m["quality"]
                total_mapped += q["mapped_observations"]
                say("PASS" if q["mapped_observations"] else "WARN", f"mapped {q['mapped_observations']} observations; "
                    f"excluded by status {q['excluded_by_status']}; unit-rejected {len(q['unit_rejected'])}")
                if q["unit_rejected"]:
                    say("INFO", f"unit-rejected examples: {q['unit_rejected'][:3]}")
                say("INFO", f"unmapped codes (not used by the scores, e.g. height/weight/lipids): {len(q['unmapped_codes'])}")
                say("INFO", f"snapshot as of the newest chart entry {m['as_of'].isoformat()}: {m['snapshot']}")
                bundle = {"resourceType": "Bundle", "type": "collection", "entry": [{"resource": x} for x in res]}
                live = app.post("/api/v1/fhir/evaluate", json=bundle)
                if live.status_code != 200:
                    say("FAIL", f"/api/v1/fhir/evaluate -> HTTP {live.status_code} {live.text[:200]}")
                    continue
                lj = live.json()
                say("PASS", f"/api/v1/fhir/evaluate answered: assessed={lj['assessed']}, tier={lj.get('tier')}, "
                            f"summary={str(lj.get('summary'))[:110]!r}")
                # Sandbox charts are frozen in the past, so "as of now" gives Not assessed (correct). Replay the same
                # data as of the last charted time to exercise the scoring path as well.
                real = [x.at for x in m["measurements"] if not x.feature.startswith("_") and x.at <= datetime.now(timezone.utc)]
                if real:
                    t = max(real)
                    r2 = mapping.snapshot_from_bundle(res, as_of=t)
                    out = svc.evaluate_snapshot(r2["snapshot"], timepoints=r2["timepoints"])
                    say("PASS" if "tier" in out else "FAIL",
                        f"replay as of {t.isoformat()}: assessed={out['assessed']}, tier={out.get('tier')}, "
                        f"inputs={sorted(k for k in r2['snapshot'] if k not in ('age', 'sex'))}")
        finally:
            await fc.close()
    if total_mapped == 0:
        say("FAIL", "no observation could be mapped for any patient")


def main_cli() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--patients", nargs="+", default=DEFAULT_PATIENTS, help="Oracle Health sandbox patient ids")
    ap.add_argument("--window-days", type=int, default=90, help="how far back to read (sandbox charts are old)")
    ap.add_argument("--max-pages", type=int, default=2, help="pages per search (keeps the load small)")
    ap.add_argument("--skip-data", action="store_true", help="only the discovery / capability checks")
    a = ap.parse_args()
    print(f"ICU-MP vendor compatibility check, {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC. Read-only, no credentials.")
    with httpx.Client(timeout=60.0, headers={"User-Agent": UA}) as http:
        check_capability_statement(http, "Oracle Health (open sandbox)", ORACLE_OPEN)
        d = check_discovery(http, "Oracle Health (secured sandbox, provider persona)", ORACLE_SECURED)
        if d:
            check_cors(http, "Oracle Health token endpoint", d["token_endpoint"])
            check_cors(http, "Oracle Health FHIR API", f"{ORACLE_SECURED}/Observation")
        r = get(http, f"{ORACLE_SECURED}/Observation", params={"patient": "1", "category": "vital-signs"})
        if r is not None:
            say("PASS" if r.status_code == 401 else "FAIL", f"secured Observation search without a token -> HTTP {r.status_code} (expected 401)")
        check_capability_statement(http, "Epic (fhir.epic.com sandbox)", EPIC)
        d = check_discovery(http, "Epic (fhir.epic.com sandbox)", EPIC)
        if d:
            check_cors(http, "Epic token endpoint", d["token_endpoint"])
            check_cors(http, "Epic FHIR API", f"{EPIC}/Observation")
    if not a.skip_data:
        asyncio.run(check_data(a.patients, a.window_days, a.max_pages))
    print(f"\nResult: {counts['PASS']} passed, {counts['WARN']} warnings, {counts['FAIL']} failed")
    print("Not covered: the authenticated SMART launch and any hospital's own configuration (see docs/VENDOR_EHR.md).")
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main_cli())
