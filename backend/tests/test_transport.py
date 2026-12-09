"""MLLP framing over a real socket, the FHIR client against a mock EHR, and demo seeding."""

import asyncio
import json
from datetime import datetime, timezone

import httpx
import pytest

from fhir.client import FhirClient
from hl7v2 import message as hl7
from hl7v2 import mllp


def test_mllp_round_trip_on_a_real_socket():
    async def run():
        async def handler(raw: str) -> str:
            return hl7.ack(hl7.parse(raw), "AA")

        server = await mllp.serve(handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            msg = "MSH|^~\\&|A|B|ICU-MP|H|20261208||ORU^R01^ORU_R01|XYZ|P|2.6\rPID|||1^^^H^MR\r"
            reply = await mllp.send("127.0.0.1", port, msg)
        finally:
            server.close()
        return reply

    reply = asyncio.run(run())
    m = hl7.parse(reply)
    assert m.f(m.seg("MSA"), 1) == "AA" and m.f(m.seg("MSA"), 2) == "XYZ"
    assert mllp.frame("x") == b"\x0bx\x1c\x0d"


def test_fhir_client_search_paging_and_transaction():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url)))
        if request.method == "POST":
            body = json.loads(request.content)
            return httpx.Response(200, json={"resourceType": "Bundle", "type": "transaction-response",
                                             "entry": [{"response": {"status": "201"}} for _ in body["entry"]]})
        if "page=2" in str(request.url):
            return httpx.Response(200, json={"resourceType": "Bundle", "entry": [
                {"resource": {"resourceType": "Observation", "id": "2"}}]})
        if "/Patient/" in str(request.url):
            return httpx.Response(200, json={"resourceType": "Patient", "id": "p1"})
        return httpx.Response(200, json={"resourceType": "Bundle",
                                         "link": [{"relation": "next", "url": "https://ehr/fhir/Observation?page=2"}],
                                         "entry": [{"resource": {"resourceType": "Observation", "id": "1"}},
                                                   {"resource": {"resourceType": "OperationOutcome"}}]})

    async def run():
        fc = FhirClient("https://ehr/fhir")
        fc.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        found = await fc.search("Observation", {"patient": "p1"})
        resp = await fc.transaction({"resourceType": "Bundle", "type": "transaction", "entry": [{}, {}]})
        ctx = await fc.patient_context("Patient/p1")
        await fc.close()
        return found, resp, ctx

    found, resp, ctx = asyncio.run(run())
    assert [r["id"] for r in found] == ["1", "2"]          # paging followed, non-matching types dropped
    assert len(resp["entry"]) == 2
    assert ctx[0]["resourceType"] == "Patient" and calls[0][0] == "GET"


def test_fhir_client_gets_a_backend_services_token(tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    (tmp_path / "k.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                                       serialization.PrivateFormat.PKCS8,
                                                       serialization.NoEncryption()))
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("smart-configuration"):
            return httpx.Response(200, json={"token_endpoint": "https://ehr/token"})
        if request.url.path == "/token":
            seen["form"] = dict(x.split("=", 1) for x in request.content.decode().split("&"))
            return httpx.Response(200, json={"access_token": "T", "expires_in": 300})
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"resourceType": "Patient", "id": "p"})

    async def run():
        fc = FhirClient("https://ehr/fhir", client_id="icu-mp", private_key_path=str(tmp_path / "k.pem"),
                        kid="k1", scopes="system/Patient.rs")
        fc.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        await fc.read("Patient/p")
        await fc.close()

    asyncio.run(run())
    assert seen["form"]["grant_type"] == "client_credentials"
    assert "jwt-bearer" in seen["form"]["client_assertion_type"]
    assert seen["auth"] == "Bearer T"


def test_demo_seed_uses_the_real_ingestion_paths(service):
    from services import demo
    acks = demo.seed(service, n=3)
    assert acks["other"] == 0 and acks["AA"] > 30
    census = service.store.census()
    assert len(census) == 5                                   # 3 via HL7 + 2 via FHIR
    assert all(service.store.latest_assessment(p["key"]) for p in census)
    assert service.store.verify_audit()["intact"]


def test_stale_demo_census_is_replaced_and_real_patients_are_left_alone(service):
    from datetime import datetime, timedelta, timezone
    from services import demo
    now = datetime.now(timezone.utc)
    assert demo.is_stale(service)                                             # nothing seeded yet
    demo.seed(service, n=3, now=now - timedelta(hours=6))                     # a demo left running for 6 hours
    service.store.upsert_patient("mrn-REAL1", display_name="DOE, Jane", unit="MICU", bed="09", status="active")
    assert demo.is_stale(service)
    assert demo.refresh(service, n=3)["other"] == 0
    assert not demo.is_stale(service) and demo.refresh(service, n=3) is None  # current: nothing to do
    keys = demo.demo_keys(service)
    assert len(keys) == 5 and service.store.patient("mrn-REAL1")["display_name"] == "DOE, Jane"
    for k in keys:                                                            # the old run is gone, not interleaved
        series = service.store.assessment_series(k, now - timedelta(days=2))
        assert min(datetime.fromisoformat(s["as_of"]) for s in series) >= now - timedelta(hours=12, minutes=30), k
    assert service.store.verify_audit()["intact"]


def test_assessments_are_timed_by_the_data_not_by_arrival(service):
    """Replayed/late data must land at its own time; flags alone are not an assessment."""
    from datetime import datetime, timedelta
    from services import demo
    demo.seed(service, n=3)
    for p in service.store.census():
        series = service.store.assessment_series(p["key"], datetime.now().astimezone() - timedelta(days=1))
        times = [datetime.fromisoformat(s["as_of"]) for s in series]
        assert max(times) - min(times) >= timedelta(hours=10), p["key"]
        assert service.store.latest_assessment(p["key"])["news2"] is not None, p["key"]
    assert service.ingest_fhir([{"resourceType": "Patient", "id": "lonely"},
                                {"resourceType": "MedicationAdministration", "id": "m", "status": "in-progress",
                                 "medicationCodeableConcept": {"coding": [{
                                     "system": "http://www.nlm.nih.gov/research/umls/rxnorm", "code": "7512"}]},
                                 "effectiveDateTime": "2026-01-01T00:00:00Z"}]) == "fhir-lonely"
    assert service.store.latest_assessment("fhir-lonely") is None


def _mock_ehr(fail_reads: bool = False):
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    def obs(i, code, value, unit):
        return {"resourceType": "Observation", "id": f"o{i}", "status": "final",
                "category": [{"coding": [{"code": "vital-signs"}]}],
                "code": {"coding": [{"system": "http://loinc.org", "code": code}]},
                "subject": {"reference": "Patient/p9"}, "effectiveDateTime": now,
                "valueQuantity": {"value": value, "unit": unit, "system": "http://unitsofmeasure.org", "code": unit}}

    vitals = [obs(1, "8867-4", 131, "/min"), obs(2, "9279-1", 27, "/min"), obs(3, "8480-6", 86, "mm[Hg]"),
              obs(4, "59408-5", 90, "%"), obs(5, "8310-5", 38.9, "Cel")]

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if fail_reads and "/Observation/" in path:
            return httpx.Response(503, json={"resourceType": "OperationOutcome"})
        if path.endswith("/Observation/o1"):
            return httpx.Response(200, json=vitals[0])
        if path.endswith("/Patient/p9"):
            return httpx.Response(200, json={"resourceType": "Patient", "id": "p9", "gender": "male",
                                             "birthDate": "1950-01-01", "name": [{"family": "ZZTEST", "given": ["Oak"]}],
                                             "identifier": [{"type": {"coding": [{"code": "MR"}]}, "value": "SUB9"}]})
        if path.endswith("/Observation") and request.url.params.get("category") == "vital-signs":
            return httpx.Response(200, json={"resourceType": "Bundle", "entry": [{"resource": v} for v in vitals]})
        return httpx.Response(200, json={"resourceType": "Bundle", "entry": []})
    return handler


def _notification(focus: str):
    return {"resourceType": "Bundle", "type": "history", "entry": [{"resource": {
        "resourceType": "Parameters", "parameter": [
            {"name": "type", "valueCode": "event-notification"},
            {"name": "notification-event", "part": [{"name": "focus", "valueReference": {"reference": focus}}]}]}}]}


def test_subscription_notification_fetches_context_and_rescores(client, service):
    client.app.state.fhir = FhirClient("https://ehr.example/fhir/R4")
    client.app.state.fhir.http = httpx.AsyncClient(transport=httpx.MockTransport(_mock_ehr()))
    r = client.post("/api/v1/fhir/subscription", json=_notification("https://ehr.example/fhir/R4/Observation/o1"),
                    headers={"Authorization": "Bearer s3cret"})
    assert r.json() == {"ok": True, "queued": 1}
    latest = service.store.latest_assessment("mrn-SUB9")       # background task ran after the response
    assert latest and latest["tier"] in ("urgent", "emergency")
    assert service.store.patient("mrn-SUB9")["fhir_id"] == "p9"


def test_subscription_fetch_failure_goes_to_the_review_queue(client, service):
    client.app.state.fhir = FhirClient("https://ehr.example/fhir/R4")
    client.app.state.fhir.http = httpx.AsyncClient(transport=httpx.MockTransport(_mock_ehr(fail_reads=True)))
    client.post("/api/v1/fhir/subscription", json=_notification("Observation/o1"), headers={"Authorization": "Bearer s3cret"})
    items = service.store.review_items()
    assert items and "fetch failed" in items[0]["reason"]


def test_subscription_without_ehr_connection_is_queued_for_review(client, service):
    client.app.state.fhir = None
    r = client.post("/api/v1/fhir/subscription", json=_notification("Observation/o1"), headers={"Authorization": "Bearer s3cret"})
    assert r.json()["queued"] == 0 and "not configured" in service.store.review_items()[0]["reason"]


# ---------------------------------------------------------------- durable outbox

def _app(service, fhir=None):
    from types import SimpleNamespace
    return SimpleNamespace(state=SimpleNamespace(icump=service, fhir=fhir,
                                                 delivered={"pcd04": 0, "fhir": 0, "failures": 0}))


def _standalone(tmp_path, monkeypatch, db_url, name="o.db"):
    from core.config import settings
    from services.icump import IcuMp
    from services.store import Store
    monkeypatch.setattr(settings, "ACM_OUTBOUND_DIR", str(tmp_path / "pcd04"))
    monkeypatch.setattr(settings, "ACM_MLLP_HOST", "")
    return IcuMp(settings, Store(db_url(name)))


def test_outbox_survives_a_restart(tmp_path, monkeypatch, db_url):
    s1 = _standalone(tmp_path, monkeypatch, db_url)
    s1.outbox.append(("pcd04", {"alert": "a1", "message": "MSH|^~\\&|ICU-MP|H\r"}))
    s2 = _standalone(tmp_path, monkeypatch, db_url)            # same database, new process
    assert len(s2.outbox) == 1
    import main
    assert asyncio.run(main.drain_outbox(_app(s2))) == 1
    assert len(s2.outbox) == 0 and len(list((tmp_path / "pcd04").iterdir())) == 1


def test_failing_writeback_never_blocks_an_alarm_and_is_eventually_reviewed(tmp_path, monkeypatch, db_url):
    import main

    class BrokenEhr:
        async def transaction(self, bundle):
            raise RuntimeError("422 from EHR")

    s = _standalone(tmp_path, monkeypatch, db_url)
    s.outbox.append(("fhir", {"key": "k", "bundle": {"resourceType": "Bundle"}}))   # queued first
    s.outbox.append(("pcd04", {"alert": "a2", "message": "MSH|^~\\&|ICU-MP|H\r"}))
    app = _app(s, fhir=BrokenEhr())
    assert asyncio.run(main.drain_outbox(app)) == 1                     # the alarm went out
    assert app.state.delivered == {"pcd04": 1, "fhir": 0, "failures": 1}
    row = s.store.outbox_due(datetime.max.replace(tzinfo=timezone.utc))[0]
    assert row["kind"] == "fhir" and row["attempts"] == 1               # backed off, not dropped
    # after the retry budget the write-back is parked for a human, the queue moves on
    from sqlalchemy import update
    from services.store import outbox
    with s.store.engine.begin() as c:
        c.execute(update(outbox).values(attempts=main.FHIR_MAX_ATTEMPTS - 1, next_attempt_at="2000-01-01T00:00:00+00:00"))
    asyncio.run(main.drain_outbox(app))
    assert len(s.outbox) == 0 and "gave up" in s.store.review_items()[0]["reason"]


def test_acm_rejection_is_retried_not_counted_as_delivered(tmp_path, monkeypatch, db_url):
    import main
    from core.config import settings
    s = _standalone(tmp_path, monkeypatch, db_url)
    monkeypatch.setattr(settings, "ACM_MLLP_HOST", "acm.example")
    monkeypatch.setattr(settings, "ACM_MLLP_PORT", 6661)

    async def nack(host, port, text):
        return "MSH|^~\\&|ACM|H\rMSA|AE|X|busy\r"
    monkeypatch.setattr(main.mllp, "send", nack)
    s.outbox.append(("pcd04", {"alert": "a3", "message": "MSH|^~\\&|ICU-MP|H\r"}))
    assert asyncio.run(main.drain_outbox(_app(s))) == 0
    assert len(s.outbox) == 1                                            # still pending, will retry


def test_file_drop_keeps_every_message_even_within_one_second(tmp_path, monkeypatch, db_url):
    import main
    s = _standalone(tmp_path, monkeypatch, db_url)
    for level in range(3):   # raise + two escalations of the same alert, delivered together
        s.outbox.append(("pcd04", {"alert": "same-alert", "message": f"MSH|^~\\&|ICU-MP|H\rNTE|{level}\r"}))
    assert asyncio.run(main.drain_outbox(_app(s))) == 3
    assert len(list((tmp_path / "pcd04").iterdir())) == 3
