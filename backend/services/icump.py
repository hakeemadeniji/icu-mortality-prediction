"""
ICU-MP service: ingest -> normalize -> score -> decide -> explain -> deliver & record.

Synchronous core (called from FastAPI's thread pool) plus an outbox of messages for the
asynchronous delivery worker (PCD-04 alerts to the alarm manager, FHIR write-back to the
EHR). Store-and-forward means a slow or unavailable EHR never blocks scoring.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fhir import mapping
from fhir import resources as fres
from hl7v2 import message as hl7
from services import alert_policy as ap
from services import pipeline
from services.mortality_model import MortalityModel
from services.store import Store, iso

log = logging.getLogger("icu_mp")

class Outbox:
    """The service's view of the durable store-and-forward queue (see Store.outbox_*)."""

    def __init__(self, store: Store):
        self.store = store

    def append(self, entry: Tuple[str, Dict[str, Any]]) -> None:
        self.store.outbox_add(*entry)

    def __len__(self) -> int:
        return self.store.outbox_depth()


ACUTE_FLAGS = ("vasopressors", "mechanical_ventilation")
CHRONIC_FLAGS = ("metastatic_cancer", "hematologic_malignancy", "aids", "severe_comorbidity")


def _effective_time(r: Optional[Dict[str, Any]]) -> Optional[datetime]:
    """When a medication administration or procedure started (FHIR effective[x]/performed[x])."""
    if not r:
        return None
    for k in ("effectiveDateTime", "performedDateTime"):
        if r.get(k):
            return mapping.parse_dt(r[k])
    for k in ("effectivePeriod", "performedPeriod"):
        if (r.get(k) or {}).get("start"):
            return mapping.parse_dt(r[k]["start"])
    return None


def _mrn_from_patient(p: Dict[str, Any]) -> Optional[str]:
    for ident in p.get("identifier") or []:
        codes = {c.get("code") for c in (ident.get("type") or {}).get("coding", [])}
        if "MR" in codes and ident.get("value"):
            return ident["value"]
    return None


class IcuMp:
    def __init__(self, settings, store: Optional[Store] = None):
        self._lock = threading.RLock()
        self._last_writeback: Dict[str, Tuple[str, Optional[float], Optional[float], datetime]] = {}
        self.s = settings
        self.store = store or Store(settings.DATABASE_URL)
        self.model = MortalityModel.load(settings.MODEL_PATH, settings.MODEL_SHA256)
        self.challenger = (MortalityModel.load(settings.CHALLENGER_MODEL_PATH)
                           if settings.CHALLENGER_MODEL_PATH else None)
        self.policy = ap.PolicyConfig.from_settings(settings)
        self.outbox = Outbox(self.store)
        log.info("model %s %s (sha256 %s…) loaded", self.model.model_id, self.model.version, self.model.sha256[:12])

    # -- ingest: HL7 v2 (IF-04) ---------------------------------------------------------
    def ingest_hl7(self, raw: str, actor: str = "interface-engine") -> str:
        app, fac = self.s.HL7_SENDING_APP, self.s.HL7_SENDING_FACILITY
        try:
            msg = hl7.parse(raw)
        except hl7.HL7Error as e:
            self.store.to_review("hl7", f"unparseable: {e}", raw)
            return hl7.ack(None, "AR", str(e), app=app, facility=fac)
        try:
            pid = hl7.patient(msg)
        except hl7.HL7Error as e:
            self.store.to_review("hl7", str(e), raw)
            return hl7.ack(msg, "AR", str(e), app=app, facility=fac)

        mtype = msg.type
        key = f"mrn-{pid.mrn}"
        in_icu = (pid.unit.upper() in {u.upper() for u in self.s.HL7_ICU_UNITS}) if pid.unit else None
        if mtype.startswith("ADT"):
            event = mtype.split("^")[1]
            if event == "A03" or (event == "A02" and in_icu is False):
                if self.store.patient(key):
                    self.store.upsert_patient(key, status="discharged", unit=pid.unit, bed=pid.bed)
                    self.store.audit(actor, "census-leave", key, detail={"event": event})
            elif in_icu is not False:
                self.store.upsert_patient(key, mrn=pid.mrn, birth_date=pid.birth_date, sex=pid.sex,
                                          display_name=f"{pid.family}, {pid.given}".strip(", "),
                                          unit=pid.unit, bed=pid.bed, encounter_ref=pid.visit, status="active")
                self.store.audit(actor, "census-update", key, detail={"event": event})
            return hl7.ack(msg, "AA", app=app, facility=fac)

        if not mtype.startswith("ORU"):
            return hl7.ack(msg, "AR", f"unsupported message type {mtype}", app=app, facility=fac)
        known = self.store.patient(key)
        if in_icu is False or (in_icu is None and not known):
            return hl7.ack(msg, "AA", "not an ICU patient; ignored", app=app, facility=fac)
        self.store.upsert_patient(key, mrn=pid.mrn, birth_date=pid.birth_date, sex=pid.sex,
                                  display_name=f"{pid.family}, {pid.given}".strip(", ") or None,
                                  unit=pid.unit or None, bed=pid.bed or None, status="active")
        q = mapping.Quality()
        ms = mapping.measurements_from_observations(hl7.observations(msg), q)
        n = self._save(key, ms)
        self.store.audit(actor, "ingest-hl7", key, detail={"control_id": msg.control_id, "stored": n,
                                                           "unmapped": len(q.unmapped_codes)})
        if n:
            self.rescore(key)
        return hl7.ack(msg, "AA", app=app, facility=fac)

    # -- ingest: FHIR (IF-05 / IF-06) ------------------------------------------------------
    def ingest_fhir(self, resources: List[Dict[str, Any]], actor: str = "ehr-fhir") -> Optional[str]:
        g = mapping.split_bundle(resources)
        patient = (g.get("Patient") or [None])[0]
        if not patient:
            return None
        mrn = _mrn_from_patient(patient)
        key = f"mrn-{mrn}" if mrn else f"fhir-{patient['id']}"
        name = (patient.get("name") or [{}])[0]
        self.store.upsert_patient(key, mrn=mrn, fhir_id=patient.get("id"), birth_date=patient.get("birthDate"),
                                  sex=patient.get("gender"),
                                  display_name=f"{name.get('family', '')}, {' '.join(name.get('given', []))}".strip(", "),
                                  status="active")
        enc = (g.get("Encounter") or [None])[0]
        if enc:
            loc = ((enc.get("location") or [{}])[0].get("location") or {}).get("display", "")
            self.store.upsert_patient(key, encounter_ref=f"Encounter/{enc['id']}", unit=loc or None)
        ms = mapping.measurements_from_observations(g.get("Observation", []))
        # flags from conditions / medications are kept as pseudo-measurements so rescoring sees them
        snap, basis, _ = mapping.build_snapshot([], datetime.now(timezone.utc), patient=patient,
                                                conditions=g.get("Condition", []),
                                                medication_administrations=g.get("MedicationAdministration", []),
                                                procedures=g.get("Procedure", []))
        now = datetime.now(timezone.utc)
        by_ref = {f"{r['resourceType']}/{r.get('id')}": r for rs in g.values() for r in rs}
        for flag in ACUTE_FLAGS + CHRONIC_FLAGS:
            if snap.get(flag):
                src = basis.get(flag, "FHIR")
                # acute treatments are stamped at the time they started, so replay and late
                # arrival put them on the right side of each assessment; chronic flags at receipt
                at = _effective_time(by_ref.get(src)) if flag in ACUTE_FLAGS else None
                ms.append(mapping.Measurement(f"_{flag}", 1.0, min(at or now, now), src))
        n = self._save(key, ms)
        self.store.audit(actor, "ingest-fhir", key, detail={"resources": sum(map(len, g.values())), "stored": n})
        self.rescore(key)
        return key

    def _save(self, key: str, ms: List[mapping.Measurement]) -> int:
        since = datetime.now(timezone.utc) - timedelta(hours=self.s.OBSERVATION_RETENTION_HOURS)
        seen = {(r["feature"], r["source"], r["at"]) for r in self.store.measurements(key, since)}
        rows = []
        for m in ms:
            k = (m.feature, m.source, iso(m.at))
            if k not in seen:
                seen.add(k)
                rows.append({"feature": m.feature, "value": m.value, "unit": m.unit, "at": iso(m.at),
                             "source": m.source})
        return self.store.add_measurements(key, rows)

    # -- score + decide + deliver --------------------------------------------------------------
    def rescore(self, key: str, as_of: Optional[datetime] = None, actor: str = "icu-mp") -> Optional[Dict[str, Any]]:
        # scoring and alert state changes are serialised: concurrent HL7 and FHIR arrivals for one
        # patient must not both open an alert (each pass takes milliseconds)
        with self._lock:
            return self._rescore(key, as_of, actor)

    def _rescore(self, key: str, as_of: Optional[datetime], actor: str) -> Optional[Dict[str, Any]]:
        p = self.store.patient(key)
        if not p:
            return None
        rows = self.store.measurements(key, (as_of or datetime.now(timezone.utc))
                                       - timedelta(hours=self.s.OBSERVATION_RETENTION_HOURS))
        ms = [mapping.Measurement(r["feature"], r["value"], datetime.fromisoformat(r["at"]), r["source"], r["unit"] or "")
              for r in rows]
        if not ms:
            return None
        real = [m.at for m in ms if not m.feature.startswith("_") and (as_of is None or m.at <= as_of)]
        if not real:
            return None  # flags alone (e.g. an eMAR record before any vitals) are nothing to score
        as_of = as_of or min(max(real), datetime.now(timezone.utc))
        pat = {"birthDate": p.get("birth_date"), "gender": p.get("sex")}
        snap, basis, q = mapping.build_snapshot(
            [m for m in ms if not m.feature.startswith("_")], as_of, patient=pat,
            vitals_stale_hours=self.s.VITALS_STALE_HOURS, labs_window_hours=self.s.LABS_WINDOW_HOURS)
        acute_window = timedelta(hours=self.s.VITALS_STALE_HOURS * 6)
        for m in ms:
            if not m.feature.startswith("_"):
                continue
            flag = "mechanical_ventilation" if m.feature == "_ventilated" else m.feature[1:]
            # chronic comorbidities are facts about the patient, not about this moment
            if flag in CHRONIC_FLAGS or timedelta(0) <= as_of - m.at <= acute_window:
                snap[flag] = True
                basis.setdefault(flag, m.source)
        tps = mapping.timepoints([m for m in ms if not m.feature.startswith("_")], as_of, hours=12,
                                 vitals_stale_hours=self.s.VITALS_STALE_HOURS)
        result = pipeline.evaluate(snap, timepoints=tps, model=self.model, challenger=self.challenger,
                                   policy=self.policy)
        result["quality"] = q.as_dict()
        result["basis"] = basis
        result["as_of"] = iso(as_of)
        self.store.add_assessment(key, as_of, result)
        self.store.audit(actor, "score", key, detail={"tier": result["tier"], "input_hash": result["input_hash"],
                                                      "model": self.model.version, "assessed": result["assessed"]})
        if not result["assessed"]:
            # too little current data to say anything: an open alert stays exactly as it is (missing
            # data must never count towards resolving it) and nothing is written to the chart
            return result
        self._apply_policy(p, result, as_of)
        if (self.s.FHIR_WRITE_BACK and self.s.FHIR_BASE_URL and p.get("fhir_id")
                and self._writeback_due(key, result, as_of)):
            bundle = fres.build_writeback(result, patient_ref=f"Patient/{p['fhir_id']}",
                                          encounter_ref=p.get("encounter_ref") if (p.get("encounter_ref") or "")
                                          .startswith("Encounter/") else None,
                                          basis=basis, occurrence=iso(as_of))
            self.outbox.append(("fhir", {"key": key, "bundle": bundle}))
        return result

    def _writeback_due(self, key: str, result: Dict[str, Any], as_of: datetime) -> bool:
        """Chart write-back on a meaningful change or hourly; never during the silent period."""
        if not self.s.ALERTS_VISIBLE:
            return False
        news2 = next((s["score"] for s in result["assessment"]["scores"] if s["key"] == "news2" and s["computable"]), None)
        mort = (result.get("model") or {}).get("probability")
        now = (result["tier"], news2, mort, as_of)
        last = self._last_writeback.get(key)
        due = (last is None or last[0] != now[0] or last[1] != now[1]
               or (mort is not None and (last[2] is None or abs(mort - last[2]) >= 0.02))
               or as_of - last[3] >= timedelta(minutes=self.s.WRITEBACK_HEARTBEAT_MINUTES))
        if due:
            self._last_writeback[key] = now
        return due

    def _apply_policy(self, p: Dict[str, Any], result: Dict[str, Any], now: datetime) -> None:
        key = p["key"]
        active = self.store.open_alert(key)
        tier = result["tier"]
        if active and ap.RANK[tier] < ap.RANK[active["tier"]] and not result["vitals"]["sufficient"]:
            return  # a lower tier computed without current vital signs is loss of data, not recovery
        streak = 0
        if active and ap.RANK[tier] < ap.RANK[active["tier"]]:
            streak = (active.get("lower_streak") or 0) + 1
        d = ap.decide(active, tier, streak, now, self.policy)
        reason = result["reasons"][0]["code"] if result["reasons"] else "none"
        if d.action == "raise":
            alert = self.store.create_alert(key, tier, reason, result["summary"])
            self.store.audit("icu-mp", "alert-raise", key, detail={"alert": alert["id"], "tier": tier})
            self._notify(p, alert, result, 0)
        elif d.action == "upgrade":
            self.store.update_alert(active["id"], tier=tier, reason_code=reason, summary=result["summary"],
                                    status="active", last_sent_at=datetime.now(timezone.utc), lower_streak=0,
                                    acknowledged_at=None, acknowledged_by=None)
            self.store.audit("icu-mp", "alert-upgrade", key, detail={"alert": active["id"], "tier": tier})
            self._notify(p, self.store.alert(active["id"]), result, active.get("escalation_level") or 0)
        elif d.action == "resolve":
            self.store.update_alert(active["id"], status="resolved", resolved_at=datetime.now(timezone.utc),
                                    lower_streak=streak)
            self.store.audit("icu-mp", "alert-resolve", key, detail={"alert": active["id"], "why": d.reason})
        elif active:
            self.store.update_alert(active["id"], lower_streak=streak)

    def _notify(self, p: Dict[str, Any], alert: Dict[str, Any], result: Dict[str, Any], level: int) -> None:
        if not self.s.ALERTS_VISIBLE:
            return  # silent period: scored and logged, never sent
        target = ap.ESCALATION_TARGETS[min(level, len(ap.ESCALATION_TARGETS) - 1)]
        msg = hl7.pcd04_alert(alert_id=alert["id"], mrn=p.get("mrn") or p["key"], unit=p.get("unit") or "",
                              bed=p.get("bed") or "", tier=alert["tier"], reason=alert["reason_code"],
                              summary=alert["summary"], escalation_target=target,
                              app=self.s.HL7_SENDING_APP, facility=self.s.HL7_SENDING_FACILITY)
        self.outbox.append(("pcd04", {"alert": alert["id"], "message": msg}))

    # -- clinician actions ----------------------------------------------------------------
    def acknowledge(self, alert_id: str, user: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            a = self.store.alert(alert_id)
            if not a or a["status"] != "active":
                return a
            self.store.update_alert(alert_id, status="acknowledged", acknowledged_at=datetime.now(timezone.utc),
                                    acknowledged_by=user)
            self.store.audit(user, "alert-acknowledge", a["patient_key"], detail={"alert": alert_id})
            return self.store.alert(alert_id)

    def escalation_sweep(self, now: Optional[datetime] = None) -> int:
        with self._lock:
            now = now or datetime.now(timezone.utc)
            n = 0
            for a in self.store.alerts(status=["active"]):
                if ap.escalation_due(a, now, self.policy):
                    level = (a.get("escalation_level") or 0) + 1
                    self.store.update_alert(a["id"], escalation_level=level, last_sent_at=now)
                    self.store.audit("icu-mp", "alert-escalate", a["patient_key"],
                                     detail={"alert": a["id"], "level": level, "to": ap.ESCALATION_TARGETS[level]})
                    p = self.store.patient(a["patient_key"]) or {"key": a["patient_key"]}
                    self._notify(p, self.store.alert(a["id"]), {}, level)
                    n += 1
            return n

    # -- stateless evaluation (CDS Hooks, SMART app, calculator) -----------------------------
    def evaluate_resources(self, resources: Any, patient_ref: Optional[str] = None,
                           as_of: Optional[datetime] = None) -> Dict[str, Any]:
        # A live evaluation is "as of now": vital signs older than VITALS_STALE_HOURS are not current,
        # however recent the newest chart entry is. (Found on the Oracle Health sandbox, whose charts
        # are weeks old: taking the newest entry as "now" scored a three-week-old chart as an emergency.)
        m = mapping.snapshot_from_bundle(resources, as_of=as_of or datetime.now(timezone.utc),
                                         vitals_stale_hours=self.s.VITALS_STALE_HOURS,
                                         labs_window_hours=self.s.LABS_WINDOW_HOURS)
        result = pipeline.evaluate(m["snapshot"], timepoints=m["timepoints"], model=self.model,
                                   policy=self.policy)
        result["quality"] = m["quality"]
        result["basis"] = m["basis"]
        result["as_of"] = iso(m["as_of"])
        pref = patient_ref or (f"Patient/{m['patient']['id']}" if m.get("patient") else None)
        if pref and result["assessed"]:
            result["fhir_writeback_preview"] = fres.build_writeback(
                result, patient_ref=pref, basis=m["basis"], occurrence=result["as_of"])
        return pipeline.public_view(result)

    def evaluate_snapshot(self, snapshot: Dict[str, Any], timepoints=None) -> Dict[str, Any]:
        return pipeline.public_view(pipeline.evaluate(snapshot, timepoints=timepoints, model=self.model,
                                                      policy=self.policy))


def write_outbound_file(directory: str, name: str, text: str) -> Path:
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_text(text.replace("\r", "\r\n"), encoding="utf-8")
    return p
