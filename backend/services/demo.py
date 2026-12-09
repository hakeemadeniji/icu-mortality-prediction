"""
Demo census: synthetic ICU patients delivered through the REAL ingestion paths.

  * ADT^A01 admits, then hourly IHE PCD-01 ORU^R01 vitals (IEEE 11073 MDC codes) and
    LIS ORU^R01 labs (LOINC) for 12 hours -> HL7 v2 parser -> mapping -> store -> pipeline;
  * vasopressor infusions as FHIR MedicationAdministration (as an eMAR would expose them);
  * two patients arrive only as FHIR Bundles (US Core vital-sign / laboratory Observations).

Patients are named ZZTEST-* (the usual convention for test patients in clinical systems).
Values come from services/synthetic_cohort.py; trajectories are interpolated from a normal
baseline so trends, alerts and escalation can be seen working. Never enable DEMO_MODE in
production.
"""

from __future__ import annotations

import random
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from services import synthetic_cohort

BASE = {"heart_rate": 78, "resp_rate": 15, "sbp": 124, "dbp": 72, "temperature": 36.9, "spo2": 97,
        "gcs": 15, "lactate": 1.0, "creatinine": 0.9, "bilirubin": 0.7, "platelets": 240, "wbc": 8.0,
        "pao2": 95, "fio2": 0.21, "bun": 14, "sodium": 139, "potassium": 4.1, "arterial_ph": 7.40,
        "bicarbonate": 24, "hematocrit": 40}

VITALS_MDC = [("heart_rate", "147842", "MDC_ECG_HEART_RATE", "MDC_DIM_BEAT_PER_MIN"),
              ("resp_rate", "151562", "MDC_RESP_RATE", "MDC_DIM_RESP_PER_MIN"),
              ("sbp", "150021", "MDC_PRESS_BLD_NONINV_SYS", "MDC_DIM_MMHG"),
              ("dbp", "150022", "MDC_PRESS_BLD_NONINV_DIA", "MDC_DIM_MMHG"),
              ("spo2", "150456", "MDC_PULS_OXIM_SAT_O2", "MDC_DIM_PERCENT"),
              ("temperature", "150364", "MDC_TEMP_BODY", "MDC_DIM_DEGC")]
LABS_LOINC = [("lactate", "2524-7", "Lactate", "mmol/L"), ("creatinine", "2160-0", "Creatinine", "mg/dL"),
              ("bilirubin", "1975-2", "Bilirubin total", "mg/dL"), ("platelets", "777-3", "Platelets", "10*3/uL"),
              ("wbc", "6690-2", "WBC", "10*3/uL"), ("pao2", "2703-7", "pO2 arterial", "mm[Hg]"),
              ("bun", "3094-0", "BUN", "mg/dL"), ("sodium", "2951-2", "Sodium", "mmol/L"),
              ("potassium", "2823-3", "Potassium", "mmol/L"), ("arterial_ph", "2744-1", "pH arterial", "[pH]"),
              ("bicarbonate", "1963-8", "Bicarbonate", "mmol/L"), ("hematocrit", "4544-3", "Hematocrit", "%")]
NAMES = ["Alder", "Birch", "Cedar", "Dogwood", "Elm", "Fir", "Ginkgo", "Hazel", "Ivy", "Juniper",
         "Kauri", "Larch"]


def _ts(dt: datetime) -> str:
    return dt.strftime("%Y%m%d%H%M%S+0000")


def _msh(t: datetime, mtype: str, app: str) -> str:
    return f"MSH|^~\\&|{app}|HOSPITAL|ICU-MP|HOSPITAL|{_ts(t)}||{mtype}|{uuid.uuid4().hex[:16]}|P|2.6"


def _interp(final: Dict[str, Any], frac: float, rng: random.Random, key: str) -> float:
    b, f = BASE[key], final.get(key)
    if f is None:
        f = b
    v = b + (float(f) - b) * frac
    noise = {"heart_rate": 3, "resp_rate": 1, "sbp": 4, "dbp": 3, "spo2": 0.6, "temperature": 0.1}.get(key, 0)
    return v + rng.gauss(0, noise) if noise else v


def _pick_patients(n: int) -> List[Dict[str, Any]]:
    snaps, ys = synthetic_cohort.generate_cohort(n=400, seed=11)
    # spread across risk: take sickest, middling and well patients by SOFA-ish burden
    scored = sorted(zip(snaps, ys), key=lambda t: (t[0].get("lactate") or 0) + (15 - (t[0].get("gcs") or 15)))
    picks = [scored[i] for i in (399, 395, 390, 380, 300, 250, 200, 150, 60, 20, 5, 0)][:n]
    return [p[0] for p in picks]


def hl7_messages(now: datetime, n: int = 10, seed: int = 7) -> List[Dict[str, Any]]:
    """Return [{"key", "mrn", "messages": [hl7 text...], "fhir": [resources...]}]."""
    rng = random.Random(seed)
    out = []
    patterns = ["deteriorating", "deteriorating", "stable", "deteriorating", "improving", "stable",
                "improving", "stable", "stable", "stable"]
    for i, final in enumerate(_pick_patients(n)):
        mrn = f"DEMO{1000 + i}"
        bed = f"{i + 1:02d}"
        age = int(final.get("age") or 60)
        dob = (now - timedelta(days=365.25 * age + 40)).strftime("%Y%m%d")
        sex = "M" if final.get("sex") == "M" else "F"
        pid = f"PID|||{mrn}^^^HOSPITAL^MR||ZZTEST^{NAMES[i]}||{dob}|{sex}"
        pv1 = f"PV1||I|MICU^^{bed}^HOSPITAL||||||||||||||||V{mrn}"
        start = now - timedelta(hours=12)
        msgs = [f"{_msh(start, 'ADT^A01^ADT_A01', 'ADT')}\rEVN|A01|{_ts(start)}\r{pid}\r{pv1}\r"]
        pattern = patterns[i % len(patterns)]
        for h in range(13):
            t = start + timedelta(hours=h)
            frac = {"deteriorating": h / 12, "improving": 1 - 0.75 * h / 12, "stable": 1.0}[pattern]
            obx = []
            for j, (key, code, ref, unit) in enumerate(VITALS_MDC, start=1):
                v = _interp(final, frac, rng, key)
                if key == "spo2":
                    v = min(v, 100)
                obx.append(f"OBX|{j}|NM|{code}^{ref}^MDC|1.0.{j}.0|{v:.1f}|{unit}^{unit}^MDC|||||R|||{_ts(t)}||||"
                           f"MONITOR-{bed}^^0012345600{i:02d}^EUI-64")
            if final.get("mechanical_ventilation"):
                obx.append(f"OBX|{len(obx) + 1}|ST|184352^MDC_VENT_MODE^MDC|1.0.9.0|SIMV||||||R|||{_ts(t)}")
            fio2 = _interp(final, frac, rng, "fio2") * 100
            obx.append(f"OBX|{len(obx) + 1}|NM|3150-0^Inhaled oxygen concentration^LN||{fio2:.0f}|%^%^UCUM|||||F|||{_ts(t)}")
            gcs = round(_interp(final, frac, rng, "gcs"))
            obx.append(f"OBX|{len(obx) + 1}|NM|9269-2^Glasgow coma score total^LN||{gcs}|{{score}}^^UCUM|||||F|||{_ts(t)}")
            msgs.append("\r".join([_msh(t, "ORU^R01^ORU_R01", "MDI-GATEWAY"), pid, pv1,
                                   f"OBR|1|||182777000^monitoring of patient^SCT|||{_ts(t)}"] + obx) + "\r")
            if h in (0, 6, 11):
                labs = [f"OBX|{j}|NM|{code}^{name}^LN||{_interp(final, frac, rng, key):.2f}|{unit}^{unit}^UCUM|||||F|||{_ts(t)}"
                        for j, (key, code, name, unit) in enumerate(LABS_LOINC, start=1)]
                msgs.append("\r".join([_msh(t, "ORU^R01^ORU_R01", "LIS"), pid, pv1,
                                       f"OBR|1|||24323-8^Comprehensive metabolic panel^LN|||{_ts(t)}"] + labs) + "\r")
        fhir: List[Dict[str, Any]] = []
        if final.get("vasopressors"):
            fhir = [{"resourceType": "Patient", "id": f"demo-{i}", "identifier": [
                        {"type": {"coding": [{"code": "MR"}]}, "value": mrn}],
                     "birthDate": f"{dob[:4]}-{dob[4:6]}-{dob[6:]}", "gender": "male" if sex == "M" else "female"},
                    {"resourceType": "MedicationAdministration", "id": f"demo-ma-{i}", "status": "in-progress",
                     "medicationCodeableConcept": {"coding": [{"system": "http://www.nlm.nih.gov/research/umls/rxnorm",
                                                               "code": "7512", "display": "norepinephrine"}]},
                     "subject": {"reference": f"Patient/demo-{i}"},
                     "effectivePeriod": {"start": (now - timedelta(hours=3)).isoformat()}}]
        out.append({"key": f"mrn-{mrn}", "mrn": mrn, "messages": msgs, "fhir": fhir})
    return out


def fhir_bundles(now: datetime, seed: int = 9) -> List[Dict[str, Any]]:
    """Two patients delivered purely as US Core FHIR resources."""
    rng = random.Random(seed)
    bundles = []
    specs = [("demo-f1", "ZZTEST", "Linden", "1951-03-02", "female",
              {"heart_rate": 118, "resp_rate": 27, "sbp": 92, "dbp": 55, "temperature": 38.6, "spo2": 91,
               "gcs": 14, "lactate": 3.4, "creatinine": 2.1, "platelets": 96, "wbc": 17.5, "fio2": 0.4}),
             ("demo-f2", "ZZTEST", "Maple", "1983-11-20", "male",
              {"heart_rate": 84, "resp_rate": 16, "sbp": 128, "dbp": 76, "temperature": 37.1, "spo2": 97,
               "gcs": 15, "lactate": 1.1, "creatinine": 0.9, "platelets": 230, "wbc": 8.4, "fio2": 0.21})]
    loinc_vitals = {"heart_rate": ("8867-4", "/min"), "resp_rate": ("9279-1", "/min"), "temperature": ("8310-5", "Cel"),
                    "spo2": ("59408-5", "%"), "gcs": ("9269-2", "{score}"), "fio2": ("3150-0", "%")}
    loinc_labs = {"lactate": ("2524-7", "mmol/L"), "creatinine": ("14682-9", "umol/L"),
                  "platelets": ("777-3", "10*3/uL"), "wbc": ("6690-2", "10*3/uL")}
    for pid, fam, given, dob, gender, final in specs:
        res: List[Dict[str, Any]] = [{"resourceType": "Patient", "id": pid, "name": [{"family": fam, "given": [given]}],
                                      "birthDate": dob, "gender": gender,
                                      "identifier": [{"type": {"coding": [{"code": "MR"}]}, "value": pid.upper()}]}]
        for h in range(0, 13, 2):
            t = (now - timedelta(hours=12 - h)).isoformat(timespec="seconds")
            frac = h / 12
            for key, (code, unit) in loinc_vitals.items():
                v = BASE[key] + (final[key] - BASE[key]) * frac
                if key == "fio2":
                    v *= 100
                elif key == "gcs":
                    v = min(15, round(v))
                else:
                    v += rng.gauss(0, 0.5)
                res.append({"resourceType": "Observation", "id": f"{pid}-{key}-{h}", "status": "final",
                            "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category",
                                                      "code": "vital-signs"}]}],
                            "code": {"coding": [{"system": "http://loinc.org", "code": code}]},
                            "subject": {"reference": f"Patient/{pid}"}, "effectiveDateTime": t,
                            "valueQuantity": {"value": round(v, 1), "system": "http://unitsofmeasure.org", "code": unit}})
            res.append({"resourceType": "Observation", "id": f"{pid}-bp-{h}", "status": "final",
                        "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category",
                                                  "code": "vital-signs"}]}],
                        "code": {"coding": [{"system": "http://loinc.org", "code": "85354-9"}]},
                        "subject": {"reference": f"Patient/{pid}"}, "effectiveDateTime": t,
                        "component": [
                            {"code": {"coding": [{"system": "http://loinc.org", "code": "8480-6"}]},
                             "valueQuantity": {"value": round(BASE["sbp"] + (final["sbp"] - BASE["sbp"]) * frac),
                                               "code": "mm[Hg]"}},
                            {"code": {"coding": [{"system": "http://loinc.org", "code": "8462-4"}]},
                             "valueQuantity": {"value": round(BASE["dbp"] + (final["dbp"] - BASE["dbp"]) * frac),
                                               "code": "mm[Hg]"}}]})
            if h in (0, 6, 12):
                for key, (code, unit) in loinc_labs.items():
                    v = BASE[key] + (final[key] - BASE[key]) * frac
                    if unit == "umol/L":
                        v *= 88.42
                    res.append({"resourceType": "Observation", "id": f"{pid}-{key}-{h}", "status": "final",
                                "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category",
                                                          "code": "laboratory"}]}],
                                "code": {"coding": [{"system": "http://loinc.org", "code": code}]},
                                "subject": {"reference": f"Patient/{pid}"}, "effectiveDateTime": t,
                                "valueQuantity": {"value": round(v, 2), "code": unit}})
        bundles.append({"resourceType": "Bundle", "type": "collection",
                        "entry": [{"fullUrl": f"{r['resourceType']}/{r['id']}", "resource": r} for r in res]})
    return bundles


def demo_keys(service) -> List[str]:
    return [p["key"] for p in service.store.all_patients() if (p.get("display_name") or "").startswith("ZZTEST")]


def is_stale(service) -> bool:
    """True when there is no demo census, or its newest reading is older than vital signs stay valid."""
    latest = [a["as_of"] for a in (service.store.latest_assessment(k) for k in demo_keys(service)) if a]
    if not latest:
        return True
    age = datetime.now(timezone.utc) - datetime.fromisoformat(max(latest))
    return age > timedelta(hours=service.s.VITALS_STALE_HOURS)


def refresh(service, n: int = 10) -> Optional[Dict[str, int]]:
    """Keep the demo looking like a live unit: once the synthetic readings have gone stale, replace
    the ZZTEST patients with a fresh 12 hours of data. Does nothing while the data is current, and
    never touches a patient that is not a ZZTEST demo patient."""
    if not is_stale(service):
        return None
    with service._lock:
        keys = demo_keys(service)
        service.store.forget_patients(keys)
        for k in keys:
            service._last_writeback.pop(k, None)
    if keys:
        service.store.audit("icu-mp", "demo-refresh", "census", detail={"patients": len(keys)})
    return seed(service, n)


def seed(service, n: int = 10, now: Optional[datetime] = None) -> Dict[str, int]:
    now = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    acks = {"AA": 0, "other": 0}
    for p in hl7_messages(now, n):
        if p["fhir"]:
            p["messages"].insert(1, None)  # vasopressor eMAR record arrives after admission
        for m in p["messages"]:
            if m is None:
                service.ingest_fhir(p["fhir"], actor="demo-emar")
                continue
            ack = service.ingest_hl7(m, actor="demo-interface-engine")
            acks["AA" if "MSA|AA" in ack else "other"] += 1
    for b in fhir_bundles(now):
        key = service.ingest_fhir([b], actor="demo-ehr-fhir")
        for h in range(1, 13):  # replay the history so the worklist trend is populated
            service.rescore(key, as_of=now - timedelta(hours=12 - h), actor="demo-replay")
    for p in service.store.census():
        if p.get("unit") or p["key"] not in demo_keys(service):
            continue
        service.store.upsert_patient(p["key"], unit="MICU", bed=f"F{p['key'][-1]}")
    return acks
