"""Shapes seen on the Oracle Health (Cerner) open FHIR R4 sandbox, 2026-12-09, trimmed to what matters.

Fixtures are fictional sandbox test patients only; ids are shortened. See docs/VENDOR_EHR.md.
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from fhir import mapping
from fhir import client as fclient
from fhir.client import FhirClient

CERNER72 = "https://fhir.cerner.com/ec2458f2-1e24-41c8-b71b-0e701af7583d/codeSet/72"
NOW = datetime.now(timezone.utc)


def iso(hours_ago):
    return (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def cerner_obs(oid, proprietary, loincs, text, value, unit, ucum, hours_ago=1.0, status="final"):
    coding = [{"system": CERNER72, "code": proprietary, "display": text, "userSelected": True}]
    coding += [{"system": "http://loinc.org", "code": c} for c in loincs]
    vq = {"value": value, "unit": unit}
    if ucum is not None:
        vq.update(system="http://unitsofmeasure.org", code=ucum)
    return {"resourceType": "Observation", "id": oid, "status": status,
            "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category",
                                      "code": "vital-signs"}]}],
            "code": {"coding": coding, "text": text}, "effectiveDateTime": iso(hours_ago), "valueQuantity": vq}


def cerner_bp(oid, sys_, dia, hours_ago=1.0):
    def comp(prop, loinc, name, v):
        return {"code": {"coding": [{"system": CERNER72, "code": prop, "display": name, "userSelected": True},
                                    {"system": "http://loinc.org", "code": loinc},
                                    {"system": "http://loinc.org", "code": "85354-9"}], "text": name},
                "valueQuantity": {"value": v, "unit": "mmHg", "system": "http://unitsofmeasure.org",
                                  "code": "mm[Hg]"}}
    return {"resourceType": "Observation", "id": oid, "status": "final",
            "code": {"coding": [{"system": "http://loinc.org", "code": "85354-9"}], "text": "Blood pressure"},
            "effectiveDateTime": iso(hours_ago),
            "component": [comp("703501", "8480-6", "Systolic Blood Pressure", sys_),
                          comp("703516", "8462-4", "Diastolic Blood Pressure", dia)]}


def snap(*obs):
    return mapping.snapshot_from_bundle({"resourceType": "Bundle", "entry": [{"resource": o} for o in obs]})


def test_cerner_vitals_with_proprietary_and_multiple_loinc_codes_map():
    m = snap(cerner_obs("VS-1", "1164554", ["69000-8", "8867-4"], "Pulse Sitting", 118, "bpm", "/min"),
             cerner_obs("VS-2", "703540", ["9279-1"], "Respiratory Rate", 30, "br/min", "/min"),
             cerner_obs("VS-3", "703498", ["2708-6", "59408-5"], "Oxygen Saturation", 86, "%", "%"),
             cerner_obs("VS-4", "703558", ["8310-5", "8331-1"], "Temperature Oral", 37.7, "degC", "Cel"),
             cerner_bp("BP-1", 148, 90))
    s = m["snapshot"]
    assert (s["heart_rate"], s["resp_rate"], s["spo2"], s["temperature"], s["sbp"], s["dbp"]) == \
        (118, 30, 86, 37.7, 148, 90)
    assert m["basis"]["sbp"] == "Observation/BP-1" and m["basis"]["heart_rate"] == "Observation/VS-1"
    assert m["quality"]["unit_rejected"] == []


def test_oral_temperature_loinc_alone_maps():
    s = snap(cerner_obs("T", "703558", ["8331-1"], "Temperature Oral", 38.4, "degC", "Cel"))["snapshot"]
    assert s["temperature"] == 38.4


def test_respiratory_rate_unit_without_ucum_code_is_rejected_and_reported_not_guessed():
    m = snap(cerner_obs("RR", "703540", ["9279-1"], "Respiratory Rate", 22, "minutes", None))
    assert "resp_rate" not in m["snapshot"]
    assert m["quality"]["unit_rejected"] == ["Observation/RR: resp_rate in 'minutes'"]


def test_entered_in_error_vital_is_excluded():
    m = snap(cerner_obs("E", "703558", ["8310-5"], "Temperature Oral", 37.2, "degC", "Cel", status="entered-in-error"))
    assert "temperature" not in m["snapshot"] and m["quality"]["excluded_by_status"] == 1


def test_corrected_status_is_used():
    s = snap(cerner_obs("C", "703558", ["8310-5"], "Temperature Oral", 36.9, "degC", "Cel", status="corrected"))
    assert s["snapshot"]["temperature"] == 36.9


def test_future_dated_observation_does_not_make_current_vitals_stale():
    """The sandbox holds observations dated 2029 and 2099; one of them must not move 'now'."""
    future = cerner_obs("F", "703558", ["8310-5"], "Temperature Oral", 31.0, "degC", "Cel", status="corrected")
    future["effectiveDateTime"] = "2099-07-07T21:12:00.000Z"
    m = snap(cerner_obs("HR", "1164554", ["8867-4"], "Pulse", 101, "bpm", "/min", hours_ago=0.5), future)
    assert m["snapshot"]["heart_rate"] == 101
    assert "temperature" not in m["snapshot"]          # the future value is not used either
    assert m["as_of"] <= datetime.now(timezone.utc)


# ---- client behaviour against a flaky vendor gateway -----------------------------------------------
@pytest.fixture
def no_sleep(monkeypatch):
    waits = []

    async def fake(s):
        waits.append(s)
    monkeypatch.setattr(fclient.asyncio, "sleep", fake)
    return waits


def client_with(handler):
    fc = FhirClient("https://ehr/r4/t")
    fc.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return fc


def test_gateway_timeout_is_retried_then_succeeds(no_sleep):
    seen = []

    def handler(req):
        seen.append(1)
        if len(seen) == 1:
            return httpx.Response(504, json={"code": 504, "message": "Gateway Timeout"})
        return httpx.Response(200, json={"resourceType": "Bundle", "entry": [
            {"resource": {"resourceType": "Condition", "id": "c1"}}]})

    found = asyncio.run(client_with(handler).search("Condition", {"patient": "1"}))
    assert [c["id"] for c in found] == ["c1"] and len(seen) == 2 and no_sleep == [1.0]


def test_retry_after_is_honoured_and_capped(no_sleep):
    n = []

    def handler(req):
        n.append(1)
        return httpx.Response(429, headers={"Retry-After": "120"}) if len(n) == 1 else httpx.Response(200, json={})

    asyncio.run(client_with(handler).read("Patient/1"))
    assert no_sleep == [fclient.MAX_RETRY_WAIT]


def test_persistent_failure_raises_with_the_servers_reason(no_sleep):
    def handler(req):
        return httpx.Response(503, json={"resourceType": "OperationOutcome",
                                         "issue": [{"severity": "error", "code": "timeout",
                                                    "details": {"text": "Backend is busy"}}]})

    with pytest.raises(httpx.HTTPStatusError, match="503 .*Backend is busy"):
        asyncio.run(client_with(handler).read("Patient/1"))
    assert len(no_sleep) == fclient.MAX_RETRIES


def test_client_error_is_not_retried_and_gateway_message_is_surfaced(no_sleep):
    n = []

    def handler(req):
        n.append(1)
        return httpx.Response(401, json={"code": 401, "message": 'code="urn:cerner:error:oauth2:resource-access:token-required"'})

    with pytest.raises(httpx.HTTPStatusError, match="token-required"):
        asyncio.run(client_with(handler).read("Patient/1"))
    assert len(n) == 1


def test_read_timeout_is_retried_then_raised(no_sleep):
    def handler(req):
        raise httpx.ReadTimeout("slow", request=req)

    with pytest.raises(httpx.ReadTimeout):
        asyncio.run(client_with(handler).read("Patient/1"))
    assert len(no_sleep) == fclient.MAX_RETRIES


def test_non_json_error_body_does_not_break_the_error_message(no_sleep):
    with pytest.raises(httpx.HTTPStatusError, match="404 .*not here"):
        asyncio.run(client_with(lambda req: httpx.Response(404, text="not here")).read("Patient/1"))


def test_paging_through_vendor_page_context_links_and_truncation_warning(caplog):
    def handler(req):
        # Oracle Health's next link is absolute and carries its own query (-pageContext); never re-add params
        nxt = "https://ehr/r4/t/Observation?patient=1&-pageContext=abc&-pageDirection=NEXT"
        assert "-pageContext" in str(req.url) or "category" in str(req.url)
        return httpx.Response(200, json={"resourceType": "Bundle", "link": [{"relation": "next", "url": nxt}],
                                         "entry": [{"resource": {"resourceType": "Observation", "id": "x"}}]})

    with caplog.at_level(logging.WARNING, logger="icu_mp.fhir"):
        found = asyncio.run(client_with(handler).search("Observation", {"patient": "1", "category": "vital-signs"},
                                                        max_pages=3))
    assert len(found) == 3 and "stopped after 3 pages" in caplog.text


def test_live_evaluation_is_as_of_now_so_an_old_chart_is_not_assessed(client):
    """Oracle Health's sandbox charts are weeks old; the newest entry must not count as 'now'."""
    old = [cerner_obs(f"V{i}", p, [c], t, v, u, uc, hours_ago=24 * 20)
           for i, (p, c, t, v, u, uc) in enumerate([
               ("1164554", "8867-4", "Pulse", 140, "bpm", "/min"), ("703540", "9279-1", "RR", 34, "br/min", "/min"),
               ("703498", "59408-5", "SpO2", 84, "%", "%"), ("703558", "8310-5", "Temp", 39.5, "degC", "Cel")])]
    old = [dict(o) for o in old]
    bundle = {"resourceType": "Bundle", "type": "collection",
              "entry": [{"resource": o} for o in old + [cerner_bp("B", 80, 40, hours_ago=24 * 20)]]}
    r = client.post("/api/v1/fhir/evaluate", json=bundle).json()
    assert r["assessed"] is False and r["model"] is None and r["summary"].startswith("Not assessed")
    svc = client.app.state.icump
    replay = svc.evaluate_resources(bundle, as_of=NOW - timedelta(hours=24 * 20 - 1))
    assert replay["assessed"] is True and replay["tier"] in ("urgent", "emergency")
