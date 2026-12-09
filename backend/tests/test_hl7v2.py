"""HL7 v2 parsing, PCD-01 mapping, ACK semantics and the PCD-04 alert report."""

from datetime import timezone

from fhir import mapping
from hl7v2 import message as hl7

ORU = ("MSH|^~\\&|MDI|HOSP|ICU-MP|HOSP|20261208101500+0100||ORU^R01^ORU_R01|CTRL1|P|2.6\r"
       "PID|||12345^^^HOSP^MR||DOE^JANE||19500101|F\r"
       "PV1||I|MICU^^07^HOSP||||||||||||||||V99\r"
       "OBR|1|||182777000^monitoring^SCT|||20261208101500+0100\r"
       "OBX|1|NM|150456^MDC_PULS_OXIM_SAT_O2^MDC|1.0.1.0|91|262688^MDC_DIM_PERCENT^MDC|||||R|||20261208101400+0100\r"
       "OBX|2|NM|147842^MDC_ECG_HEART_RATE^MDC|1.0.2.0|126|264864^MDC_DIM_BEAT_PER_MIN^MDC|||||R\r"
       "OBX|3|NM|2524-7^Lactate^LN||4.1|mmol/L^mmol/L^UCUM|||||F\r"
       "OBX|4|ST|184352^MDC_VENT_MODE^MDC|1.0.9.0|SIMV||||||R\r"
       "OBX|5|NM|8310-5^Temp^LN||101.3|[degF]^degF^UCUM|||||F\r"
       "OBX|6|NM|8867-4^HR^LN||999|/min^^UCUM|||||D\r")


def test_parse_header_and_patient():
    m = hl7.parse(ORU)
    assert m.type == "ORU^R01" and m.control_id == "CTRL1" and m.version == "2.6"
    p = hl7.patient(m)
    assert (p.mrn, p.birth_date, p.sex, p.unit, p.bed, p.visit) == \
        ("12345", "1950-01-01", "female", "MICU", "07", "V99")


def test_timestamps_with_offset_are_converted_to_utc():
    t = hl7.hl7_ts("20261208101500+0100")
    assert t.tzinfo == timezone.utc and (t.hour, t.minute) == (9, 15)
    assert hl7.hl7_ts("202612081015").minute == 15
    assert hl7.hl7_ts("bad") is None


def test_escape_sequences():
    m = hl7.parse("MSH|^~\\&|A|B|C|D|20260101||ORU^R01|1|P|2.5.1\rNTE|1||a\\F\\b\\S\\c\\E\\d\r")
    assert m.unescape(m.f(m.seg("NTE"), 3)) == "a|b^c\\d"


def test_pcd01_observations_map_through_the_fhir_path():
    q = mapping.Quality()
    ms = mapping.measurements_from_observations(hl7.observations(hl7.parse(ORU)), q)
    got = {m.feature: round(m.value, 1) for m in ms}
    assert got["spo2"] == 91 and got["heart_rate"] == 126 and got["lactate"] == 4.1
    assert got["temperature"] == 38.5            # °F converted
    assert "_ventilated" in got                   # ventilator mode implies ventilation
    assert q.excluded_status == 1                 # OBX-11 = D (deleted) dropped
    assert q.unvalidated == 2                     # device values (R) used, counted


def test_ack_codes():
    m = hl7.parse(ORU)
    a = hl7.parse(hl7.ack(m, "AA"))
    assert a.type == "ACK^R01" and a.f(a.seg("MSA"), 1) == "AA" and a.f(a.seg("MSA"), 2) == "CTRL1"
    assert a.f(a.msh, 5) == "MDI" and a.f(a.msh, 12) == "2.6"


def test_pcd04_report_alert_is_well_formed():
    raw = hl7.pcd04_alert(alert_id="A1", mrn="12345", unit="MICU", bed="07", tier="urgent",
                          reason="news2-urgent", summary="Urgent review | NEWS2 6", escalation_target="charge nurse")
    m = hl7.parse(raw)
    assert m.type == "ORU^R40" and m.version == "2.6"
    assert hl7.patient(m).mrn == "12345"
    obx = m.all("OBX")
    assert m.c(m.f(obx[0], 3), 2) == "MDC_EVT_ALARM"
    assert m.unescape(m.f(obx[5], 5)).startswith("Urgent review | NEWS2 6")
    assert m.f(obx[4], 8).startswith("PM")       # urgent -> medium priority


def test_service_ingest_ack_review_queue_and_census(service):
    assert "MSA|AR" in service.ingest_hl7("not hl7")
    assert "MSA|AR" in service.ingest_hl7("MSH|^~\\&|A|B|C|D|20260101||ORU^R01|9|P|2.5.1\rOBX|1|NM|x||1\r")
    assert len(service.store.review_items()) == 2

    adt = ("MSH|^~\\&|ADT|H|ICU-MP|H|20261208100000||ADT^A01^ADT_A01|A1|P|2.5.1\r"
           "PID|||12345^^^HOSP^MR||DOE^JANE||19500101|F\rPV1||I|MICU^^07^HOSP\r")
    assert "MSA|AA" in service.ingest_hl7(adt)
    assert "MSA|AA" in service.ingest_hl7(ORU)
    p = service.store.patient("mrn-12345")
    assert p["status"] == "active" and p["bed"] == "07"
    assert service.store.latest_assessment("mrn-12345")["tier"] in ("urgent", "emergency")

    ward = ORU.replace("MICU^^07", "WARD4^^01").replace("12345", "77777")
    assert "not an ICU patient" in service.ingest_hl7(ward)
    assert service.store.patient("mrn-77777") is None

    discharge = adt.replace("ADT^A01^ADT_A01", "ADT^A03^ADT_A03")
    service.ingest_hl7(discharge)
    assert service.store.patient("mrn-12345")["status"] == "discharged"
