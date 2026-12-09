"""HTTP surface: HL7 endpoint, worklist, alerts, CDS Hooks, FHIR endpoints, governance, security."""

import time
import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from core import security
from core.config import settings

T0 = datetime.now(timezone.utc) - timedelta(hours=1)


def oru(mrn="555", hr=135, rr=29, sbp=84, spo2=89, lactate=4.6, minutes=0):
    ts = (T0 + timedelta(minutes=minutes)).strftime("%Y%m%d%H%M%S+0000")
    return (f"MSH|^~\\&|MDI|H|ICU-MP|H|{ts}||ORU^R01^ORU_R01|{uuid.uuid4().hex[:10]}|P|2.6\r"
            f"PID|||{mrn}^^^H^MR||TEST^PAT||19480202|M\rPV1||I|MICU^^03^H\r"
            f"OBX|1|NM|147842^MDC_ECG_HEART_RATE^MDC||{hr}|/min|||||R|||{ts}\r"
            f"OBX|2|NM|151562^MDC_RESP_RATE^MDC||{rr}|/min|||||R|||{ts}\r"
            f"OBX|3|NM|150021^MDC_PRESS_BLD_NONINV_SYS^MDC||{sbp}|mm[Hg]|||||R|||{ts}\r"
            f"OBX|4|NM|150022^MDC_PRESS_BLD_NONINV_DIA^MDC||48|mm[Hg]|||||R|||{ts}\r"
            f"OBX|5|NM|150456^MDC_PULS_OXIM_SAT_O2^MDC||{spo2}|%|||||R|||{ts}\r"
            f"OBX|6|NM|8310-5^Temp^LN||38.7|Cel|||||F|||{ts}\r"
            f"OBX|7|NM|2524-7^Lactate^LN||{lactate}|mmol/L|||||F|||{ts}\r")


def test_hl7_endpoint_worklist_alert_and_acknowledge(client, tmp_path):
    r = client.post("/api/v1/hl7", content=oru())
    assert r.status_code == 200 and "MSA|AA" in r.text
    wl = client.get("/api/v1/patients").json()["patients"]
    assert len(wl) == 1 and wl[0]["tier"] == "emergency" and wl[0]["alert"]["status"] == "active"
    detail = client.get(f"/api/v1/patients/{wl[0]['key']}").json()
    assert detail["latest"]["model"]["drivers"] and detail["latest"]["actions"]

    # outbox delivered a PCD-04 file for the alarm manager
    deadline = time.time() + 5
    while time.time() < deadline and not list((tmp_path / "pcd04").glob("*.hl7")):
        time.sleep(0.2)
    files = list((tmp_path / "pcd04").glob("*.hl7"))
    assert files and "ORU^R40" in files[0].read_text()

    # same tier again -> suppressed (still one alert)
    client.post("/api/v1/hl7", content=oru(minutes=5))
    assert len(client.get("/api/v1/alerts").json()["alerts"]) == 1

    aid = wl[0]["alert"]["id"]
    ack = client.post(f"/api/v1/alerts/{aid}/acknowledge").json()
    assert ack["status"] == "acknowledged" and ack["acknowledged_by"] == "dev-user"


def test_alert_resolves_only_after_consecutive_recoveries(client, service):
    client.post("/api/v1/hl7", content=oru(mrn="900"))
    calm = dict(hr=80, rr=15, sbp=125, spo2=97, lactate=1.0)
    client.post("/api/v1/hl7", content=oru(mrn="900", minutes=10, **calm))
    assert service.store.open_alert("mrn-900") is not None          # hysteresis: 1 of 2
    client.post("/api/v1/hl7", content=oru(mrn="900", minutes=20, **calm))
    assert service.store.open_alert("mrn-900") is None


def lab_only(mrn, minutes, creatinine=1.0):
    ts = (T0 + timedelta(minutes=minutes)).strftime("%Y%m%d%H%M%S+0000")
    return (f"MSH|^~\\&|LIS|H|ICU-MP|H|{ts}||ORU^R01^ORU_R01|{uuid.uuid4().hex[:10]}|P|2.6\r"
            f"PID|||{mrn}^^^H^MR||TEST^PAT||19480202|M\rPV1||I|MICU^^03^H\r"
            f"OBX|1|NM|2160-0^Creatinine^LN||{creatinine}|mg/dL|||||F|||{ts}\r")


def test_missing_vital_signs_show_not_assessed_and_never_resolve_an_alert(client, service):
    client.post("/api/v1/hl7", content=oru(mrn="950", lactate=1.0, minutes=-600))   # 11 h ago: emergency
    alert = service.store.open_alert("mrn-950")
    assert alert["tier"] == "emergency"
    for minutes in (-300, -200, -100):       # only laboratory results since; the vital signs are now too old
        client.post("/api/v1/hl7", content=lab_only("950", minutes))
    latest = client.get("/api/v1/patients/mrn-950").json()["latest"]
    assert latest["assessed"] is False and latest["model"] is None and latest["tier"] == "none"
    assert latest["summary"].startswith("Not assessed") and latest["vitals"]["current"] == []
    still = service.store.open_alert("mrn-950")
    assert still["id"] == alert["id"] and still["tier"] == "emergency" and still["status"] == "active"
    row = client.get("/api/v1/patients").json()["patients"][0]
    assert row["assessed"] is False and row["mortality"] is None and row["alert"]["tier"] == "emergency"


def test_a_lower_tier_without_current_vital_signs_is_not_recovery(client, service):
    client.post("/api/v1/hl7", content=oru(mrn="951", lactate=4.6, minutes=-600))   # emergency, lactate 4.6
    for minutes in (-300, -200, -100):       # the lactate rule still fires (urgent) but no vital signs are current
        client.post("/api/v1/hl7", content=lab_only("951", minutes))
    latest = client.get("/api/v1/patients/mrn-951").json()["latest"]
    assert latest["assessed"] is True and latest["tier"] == "urgent" and not latest["vitals"]["sufficient"]
    assert service.store.open_alert("mrn-951")["tier"] == "emergency"


def test_worklist_marks_results_with_no_new_data_as_stale(client):
    client.post("/api/v1/hl7", content=oru(mrn="952", minutes=0))        # 1 h ago
    client.post("/api/v1/hl7", content=oru(mrn="953", minutes=-600))     # 11 h ago, nothing since
    rows = {r["key"]: r for r in client.get("/api/v1/patients").json()["patients"]}
    assert rows["mrn-952"]["stale"] is False and rows["mrn-953"]["stale"] is True


def test_no_data_from_the_ehr_is_not_assessed_and_gives_no_card_or_writeback(client):
    patient = {"resourceType": "Patient", "id": "n1", "birthDate": "1958-03-14", "gender": "female"}
    r = client.post("/api/v1/fhir/evaluate", json={"resourceType": "Bundle", "type": "collection",
                                                   "entry": [{"resource": patient}]}).json()
    assert r["assessed"] is False and r["model"] is None and "fhir_writeback_preview" not in r
    assert r["summary"].startswith("Not assessed — 0 of 5 core vital signs are current")
    cds = client.post("/cds-services/icu-mp-deterioration", json={
        "hook": "patient-view", "hookInstance": str(uuid.uuid4()),
        "context": {"userId": "Practitioner/1", "patientId": "n1"}, "prefetch": {"patient": patient}})
    assert cds.status_code == 200 and cds.json() == {"cards": []}


def test_escalation_sweep(client, service):
    client.post("/api/v1/hl7", content=oru(mrn="901"))
    a = service.store.open_alert("mrn-901")
    assert service.escalation_sweep(datetime.now(timezone.utc) + timedelta(minutes=3)) == 1
    assert service.store.alert(a["id"])["escalation_level"] == 1


def test_evaluate_and_risk_endpoints(client):
    snap = {"age": 70, "heart_rate": 125, "resp_rate": 28, "sbp": 85, "temperature": 38.8, "spo2": 90,
            "gcs": 13, "lactate": 4.2}
    r = client.post("/api/v1/evaluate", json={"snapshot": snap}).json()
    assert r["tier"] == "emergency" and r["model"]["probability"] > 0
    assert client.post("/api/v1/risk/assess", json=snap).json()["computed_count"] > 3
    assert client.get("/api/v1/model/card").json()["model_id"] == "icu-mp-mortality"


def fhir_bundle(pid="f1"):
    now = datetime.now(timezone.utc)
    obs = lambda code, v, u, oid: {"resourceType": "Observation", "id": oid, "status": "final",
                                   "code": {"coding": [{"system": "http://loinc.org", "code": code}]},
                                   "subject": {"reference": f"Patient/{pid}"},
                                   "effectiveDateTime": (now - timedelta(minutes=20)).isoformat(),
                                   "valueQuantity": {"value": v, "code": u}}
    return {"resourceType": "Bundle", "type": "collection", "entry": [{"resource": r} for r in [
        {"resourceType": "Patient", "id": pid, "birthDate": "1945-05-05", "gender": "male"},
        obs("8867-4", 131, "/min", "o1"), obs("9279-1", 30, "/min", "o2"), obs("8480-6", 82, "mm[Hg]", "o3"),
        obs("59408-5", 88, "%", "o4"), obs("8310-5", 101.5, "[degF]", "o5"), obs("2524-7", 5.0, "mmol/L", "o6")]]}


def test_fhir_evaluate_returns_writeback_preview(client):
    r = client.post("/api/v1/fhir/evaluate", json=fhir_bundle()).json()
    assert r["snapshot"]["temperature"] == pytest.approx(38.6, abs=0.1)
    types = [e["resource"]["resourceType"] for e in r["fhir_writeback_preview"]["entry"]]
    assert "RiskAssessment" in types and "Provenance" in types


def test_fhir_ingest_creates_patient(client, service):
    assert client.post("/api/v1/fhir/ingest", json=fhir_bundle("f9")).json()["patient_key"] == "fhir-f9"
    assert service.store.latest_assessment("fhir-f9")["tier"] == "emergency"


def test_cds_hooks_discovery_service_and_feedback(client, service):
    d = client.get("/cds-services").json()["services"][0]
    assert d["hook"] == "patient-view" and "patient" in d["prefetch"]
    b = fhir_bundle("c1")
    pre = {"patient": b["entry"][0]["resource"], "vitals": {"resourceType": "Bundle", "entry": b["entry"][1:]}}
    r = client.post(f"/cds-services/{d['id']}", json={
        "hook": "patient-view", "hookInstance": str(uuid.uuid4()),
        "context": {"userId": "Practitioner/1", "patientId": "c1"}, "prefetch": pre}).json()
    card = r["cards"][0]
    assert card["indicator"] == "critical" and len(card["summary"]) <= 140
    assert card["links"][0]["type"] == "smart" and card["overrideReasons"]
    fb = client.post(f"/cds-services/{d['id']}/feedback", json={"feedback": [
        {"card": card["uuid"], "outcome": "overridden",
         "overrideReason": {"reason": {"code": "already-aware"}}, "outcomeTimestamp": "2026-12-08T10:00:00Z"}]})
    assert fb.status_code == 200 and service.store.counts()["cds_feedback"] == 1
    assert client.post(f"/cds-services/{d['id']}", json={"hook": "order-sign", "context": {}}).status_code == 400


def test_subscription_endpoint(client):
    assert client.post("/api/v1/fhir/subscription", json={}).status_code == 401
    hs = {"resourceType": "Bundle", "type": "history", "entry": [{"resource": {
        "resourceType": "Parameters", "parameter": [{"name": "type", "valueCode": "handshake"}]}}]}
    r = client.post("/api/v1/fhir/subscription", json=hs, headers={"Authorization": "Bearer s3cret"})
    assert r.json() == {"ok": True, "type": "handshake"}
    tmpl = client.get("/api/v1/fhir/subscription").json()
    assert tmpl["resourceType"] == "Subscription" and tmpl["channel"]["endpoint"].endswith("/fhir/subscription")


def test_governance_audit_chain_detects_tampering(client, service):
    client.post("/api/v1/hl7", content=oru(mrn="777"))
    assert client.get("/api/v1/governance/audit/verify").json()["intact"] is True
    from sqlalchemy import update
    from services.store import audit
    with service.store.engine.begin() as c:
        c.execute(update(audit).where(audit.c.seq == 2).values(actor="someone-else"))
    v = client.get("/api/v1/governance/audit/verify").json()
    assert v["intact"] is False and v["broken_at_seq"] == 2


def test_governance_monitoring_and_outcomes(client):
    client.post("/api/v1/hl7", content=oru(mrn="501"))
    client.post("/api/v1/hl7", content=oru(mrn="502", hr=78, rr=14, sbp=128, spo2=98, lactate=0.9))
    assert client.post("/api/v1/governance/outcomes", json=[{"patient_key": "mrn-501", "died": True},
                                                            {"patient_key": "mrn-502", "died": False}]).json() == {"recorded": 2}
    m = client.get("/api/v1/governance/monitoring").json()
    assert m["assessments_24h"] >= 2 and m["performance_on_known_outcomes"]["auroc"] == 1.0
    s = client.get("/api/v1/governance/summary").json()
    assert s["versions"]["model_sha256"] and s["counts"]["patients_active"] == 2
    assert "icump_alerts_open" in client.get("/metrics").text


def _rsa():
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                          serialization.NoEncryption())
    return k, pem


def test_jwks_publishes_backend_services_public_key(client, tmp_path, monkeypatch):
    _, pem = _rsa()
    (tmp_path / "k.pem").write_bytes(pem)
    monkeypatch.setattr(settings, "FHIR_PRIVATE_KEY_PATH", str(tmp_path / "k.pem"))
    keys = client.get("/.well-known/jwks.json").json()["keys"]
    assert keys[0]["alg"] == "RS384" and keys[0]["kty"] == "RSA" and "d" not in keys[0]


def test_client_assertion_is_a_valid_rs384_jwt(tmp_path):
    from fhir.client import FhirClient
    k, pem = _rsa()
    (tmp_path / "k.pem").write_bytes(pem)
    fc = FhirClient("https://ehr/fhir", client_id="icu-mp", private_key_path=str(tmp_path / "k.pem"), kid="k1")
    tok = fc.client_assertion("https://ehr/token")
    claims = jwt.decode(tok, k.public_key(), algorithms=["RS384"], audience="https://ehr/token")
    assert claims["iss"] == claims["sub"] == "icu-mp" and jwt.get_unverified_header(tok)["kid"] == "k1"


def test_oidc_mode_requires_a_valid_token(client, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_MODE", "oidc")
    assert client.get("/api/v1/patients").status_code == 401
    k, _ = _rsa()

    class FakeJwks:
        def get_signing_key_from_jwt(self, token):
            return type("K", (), {"key": k.public_key()})()

    monkeypatch.setattr(security, "_oidc_jwks_url", lambda iss: "https://idp/jwks")
    monkeypatch.setattr(security, "_jwks_client", lambda url: FakeJwks())
    monkeypatch.setattr(settings, "OIDC_ISSUER", "https://idp")
    good = jwt.encode({"iss": "https://idp", "sub": "nurse1", "exp": int(time.time()) + 60,
                       "scope": "user/RiskAssessment.rs"}, k, algorithm="RS256")
    assert client.get("/api/v1/patients", headers={"Authorization": f"Bearer {good}"}).status_code == 200
    narrow = jwt.encode({"iss": "https://idp", "sub": "x", "exp": int(time.time()) + 60,
                         "scope": "user/Patient.r"}, k, algorithm="RS256")
    assert client.get("/api/v1/patients", headers={"Authorization": f"Bearer {narrow}"}).status_code == 403
    expired = jwt.encode({"iss": "https://idp", "sub": "x", "exp": int(time.time()) - 60}, k, algorithm="RS256")
    assert client.get("/api/v1/patients", headers={"Authorization": f"Bearer {expired}"}).status_code == 401


def test_cds_client_jwt_verification(client, monkeypatch):
    k, _ = _rsa()

    class FakeJwks:
        def get_signing_key_from_jwt(self, token):
            return type("K", (), {"key": k.public_key()})()

    monkeypatch.setattr(settings, "CDS_TRUSTED_ISSUERS", {"https://ehr": "https://ehr/jwks"})
    monkeypatch.setattr(security, "_jwks_client", lambda url: FakeJwks())
    url = "http://testserver/cds-services/icu-mp-deterioration/feedback"
    tok = jwt.encode({"iss": "https://ehr", "aud": url, "exp": int(time.time()) + 60, "jti": "1"}, k,
                     algorithm="RS384")
    assert client.post(url, json={"feedback": []}).status_code == 401
    assert client.post(url, json={"feedback": []}, headers={"Authorization": f"Bearer {tok}"}).status_code == 200
    other = jwt.encode({"iss": "https://evil", "aud": url, "exp": int(time.time()) + 60, "jti": "2"}, k,
                       algorithm="RS384")
    assert client.post(url, json={"feedback": []}, headers={"Authorization": f"Bearer {other}"}).status_code == 401


def test_web_app_is_served_same_origin_with_strict_headers(client, tmp_path, monkeypatch):
    import main
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id=root></div>")
    (dist / "assets" / "app-1.js").write_text("console.log(1)")
    monkeypatch.setattr(main, "WEB", dist)
    for route in ("/", "/patient/fhir-a.b", "/calculator", "/launch", "/app"):
        r = client.get(route)
        assert r.status_code == 200 and "id=root" in r.text, route
        assert "frame-ancestors" in r.headers["content-security-policy"]
    # a plain-http EHR (the local sandbox) is reachable in development mode only
    assert "http://localhost:*" in client.get("/app").headers["content-security-policy"]
    monkeypatch.setattr(settings, "AUTH_MODE", "oidc")
    assert "connect-src 'self' https:;" in main.spa_headers()["Content-Security-Policy"]
    monkeypatch.setattr(settings, "AUTH_MODE", "dev")
    a = client.get("/assets/app-1.js")
    assert a.status_code == 200 and "immutable" in a.headers["cache-control"]
    assert a.headers["x-content-type-options"] == "nosniff"
    assert client.get("/assets/missing.js").status_code == 404
    assert client.get("/api/v1/does-not-exist").status_code == 404   # API misses stay JSON 404s
    (tmp_path / "secret.txt").write_text("TOPSECRET")
    for probe in ("/%2e%2e/secret.txt", "/..%2fsecret.txt", "/assets/%2e%2e/%2e%2e/secret.txt"):
        assert "TOPSECRET" not in client.get(probe).text, probe   # no path escape out of dist/


def test_smart_config_and_demo_flag_are_exposed(client):
    cfg = client.get("/api/v1/smart/config").json()
    assert cfg["client_id"] and "launch" in cfg["scope"] and "openid" in cfg["scope"]
    assert client.get("/api/v1/governance/summary").json()["demo_mode"] is False


def test_production_mode_refuses_unsafe_settings(monkeypatch):
    from core.config import Settings
    base = dict(AUTH_MODE="oidc", OIDC_ISSUER="https://idp.example.org", DEMO_MODE=False,
                SUBSCRIPTION_SECRET="x" * 32, MODEL_SHA256="ab" * 32)
    assert Settings(**base).deployment_problems() == []
    assert Settings(**{**base, "AUTH_MODE": "dev", "DEMO_MODE": True}).deployment_problems() == []
    for change, phrase in [({"DEMO_MODE": True}, "DEMO_MODE"), ({"SUBSCRIPTION_SECRET": "change-me"}, "SUBSCRIPTION_SECRET"),
                           ({"OIDC_ISSUER": ""}, "OIDC_ISSUER"), ({"MODEL_SHA256": ""}, "MODEL_SHA256"),
                           ({"AUTH_MODE": "none"}, "AUTH_MODE")]:
        assert any(phrase in p for p in Settings(**{**base, **change}).deployment_problems()), phrase


def _production_start(tmp_path, monkeypatch, model_path):
    from fastapi.testclient import TestClient
    import main
    from core.config import settings
    from services.mortality_model import MortalityModel
    for k, v in dict(AUTH_MODE="oidc", OIDC_ISSUER="https://idp.example.org", DEMO_MODE=False,
                     SUBSCRIPTION_SECRET="x" * 32, MODEL_PATH=str(model_path),
                     MODEL_SHA256=MortalityModel.load(model_path).sha256,
                     DATABASE_URL=f"sqlite:///{(tmp_path / 'p.db').as_posix()}").items():
        monkeypatch.setattr(settings, k, v)
    with TestClient(main.app):
        pass


def test_service_will_not_start_in_production_with_the_synthetic_model(tmp_path, monkeypatch):
    import pytest
    from core.config import BACKEND_DIR
    with pytest.raises(RuntimeError, match="synthetic"):
        _production_start(tmp_path, monkeypatch, BACKEND_DIR / "model_registry" / "icu-mp-mortality-synthetic.json")


def test_service_will_not_start_in_production_with_a_model_trained_only_on_public_demo_data(tmp_path, monkeypatch):
    import pytest
    from core.config import settings
    path = settings.MODEL_PATH      # the shipped model: open demo data, not validated at any site
    with pytest.raises(RuntimeError, match="not been validated at this site"):
        _production_start(tmp_path, monkeypatch, path)


def test_silent_period_shows_no_cds_cards_but_records_the_score(client, service, monkeypatch):
    monkeypatch.setattr(settings, "ALERTS_VISIBLE", False)
    b = fhir_bundle("s1")
    pre = {"patient": b["entry"][0]["resource"], "vitals": {"resourceType": "Bundle", "entry": b["entry"][1:]}}
    r = client.post("/cds-services/icu-mp-deterioration", json={
        "hook": "patient-view", "hookInstance": str(uuid.uuid4()),
        "context": {"userId": "Practitioner/1", "patientId": "s1"}, "prefetch": pre})
    assert r.status_code == 200 and r.json() == {"cards": []}
    last = service.store.audit_tail(1)[0]
    assert last["action"] == "cds-patient-view" and '"shown": false' in last["detail"] and '"tier": "emergency"' in last["detail"]


def test_chart_writeback_only_on_meaningful_change_or_hourly(service, monkeypatch):
    def result(tier="urgent", news2=6, mort=0.20):
        return {"tier": tier, "model": {"probability": mort},
                "assessment": {"scores": [{"key": "news2", "computable": True, "score": news2}]}}
    t = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
    due = service._writeback_due
    assert due("k", result(), t)                                        # first result
    assert not due("k", result(mort=0.21), t + timedelta(minutes=1))     # noise
    assert due("k", result(news2=7), t + timedelta(minutes=2))           # NEWS2 changed
    assert due("k", result(news2=7, mort=0.23), t + timedelta(minutes=3))  # mortality moved >= 2 points
    assert due("k", result("emergency", 7, 0.23), t + timedelta(minutes=4))  # tier changed
    assert not due("k", result("emergency", 7, 0.23), t + timedelta(minutes=30))
    assert due("k", result("emergency", 7, 0.23), t + timedelta(minutes=65))  # hourly heartbeat
    monkeypatch.setattr(settings, "ALERTS_VISIBLE", False)
    assert not due("k2", result(), t)                                   # silent period: never


def test_audit_trail_is_available_as_fhir_auditevents(client):
    client.get("/api/v1/patients")
    client.post("/api/v1/hl7", content=oru(mrn="AE1"), headers={"Content-Type": "text/plain"})
    b = client.get("/api/v1/governance/audit/fhir?n=20").json()
    assert b["resourceType"] == "Bundle" and b["type"] == "searchset" and b["total"] >= 2
    evs = [e["resource"] for e in b["entry"]]
    assert all(e["resourceType"] == "AuditEvent" and e["action"] in "CRUDE" and e["id"] for e in evs)
    assert {"R", "C"} <= {e["action"] for e in evs}
    assert all(len(e["entity"][0]["detail"][0]["valueString"]) == 64 for e in evs)   # chain hash
