"""
Persistence for ICU-MP (SQLAlchemy Core: SQLite for one node, PostgreSQL in production).

Tables
  patients       ICU census (from ADT and first results)
  measurements   rolling feature window per patient (pruned after OBSERVATION_RETENTION_HOURS)
  assessments    every evaluation; shadow-model output kept in its own column, never displayed
  alerts         alert lifecycle: active -> acknowledged -> resolved, with escalation level
  audit          append-only, hash-chained log (each row hashes the previous row's hash)
  review_queue   messages that could not be matched or parsed, for the interface analyst
  cds_feedback   CDS Hooks feedback (card accepted / overridden, with reason)
  outcomes       discharge outcome per patient, for calibration monitoring

Times are stored as ISO-8601 UTC strings, which sort correctly as text on both databases.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import text as sql_text
from sqlalchemy import (Column, Float, Integer, MetaData, String, Table, Text, and_, create_engine, delete,
                        func, insert, select, update)

md = MetaData()

patients = Table(
    "patients", md,
    Column("key", String(64), primary_key=True),
    Column("mrn", String(64), index=True), Column("fhir_id", String(64), index=True),
    Column("display_name", String(128)), Column("birth_date", String(10)), Column("sex", String(8)),
    Column("unit", String(32)), Column("bed", String(32)), Column("encounter_ref", String(128)),
    Column("status", String(16), default="active"),
    Column("admitted_at", String(32)), Column("updated_at", String(32)),
)
measurements = Table(
    "measurements", md,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("patient_key", String(64), index=True), Column("feature", String(32)),
    Column("value", Float), Column("unit", String(32)), Column("at", String(32), index=True),
    Column("source", String(128)),
)
assessments = Table(
    "assessments", md,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("patient_key", String(64), index=True), Column("created_at", String(32)),
    Column("as_of", String(32), index=True), Column("tier", String(16)), Column("mortality", Float),
    Column("news2", Float), Column("sofa", Float), Column("summary", Text),
    Column("model_version", String(32)), Column("input_hash", String(32)),
    Column("shadow_mortality", Float), Column("shadow_model_version", String(32)),
    Column("payload", Text),
)
alerts = Table(
    "alerts", md,
    Column("id", String(36), primary_key=True), Column("patient_key", String(64), index=True),
    Column("tier", String(16)), Column("reason_code", String(48)), Column("summary", Text),
    Column("status", String(16), index=True), Column("created_at", String(32)),
    Column("last_sent_at", String(32)), Column("escalation_level", Integer, default=0),
    Column("lower_streak", Integer, default=0), Column("acknowledged_at", String(32)),
    Column("acknowledged_by", String(128)), Column("resolved_at", String(32)),
)
audit = Table(
    "audit", md,
    Column("seq", Integer, primary_key=True, autoincrement=True),
    Column("ts", String(32)), Column("actor", String(128)), Column("action", String(32)),
    Column("entity", String(128)), Column("outcome", String(16)), Column("detail", Text),
    Column("prev_hash", String(64)), Column("hash", String(64)),
)
review_queue = Table(
    "review_queue", md,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("received_at", String(32)), Column("source", String(32)), Column("reason", Text),
    Column("raw", Text),
)
cds_feedback = Table(
    "cds_feedback", md,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("received_at", String(32)), Column("card_id", String(64)), Column("outcome", String(32)),
    Column("override_reason", String(128)), Column("raw", Text),
)
# Store-and-forward queue for outbound messages (PCD-04 alarms, FHIR write-back). Durable, so
# a restart or an ACM / EHR outage never loses an alarm; alarms are always delivered first.
outbox = Table(
    "outbox", md,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("kind", String(16), index=True), Column("payload", Text),
    Column("status", String(16), index=True, default="pending"),  # pending | sent | failed
    Column("attempts", Integer, default=0), Column("last_error", Text),
    Column("created_at", String(32)), Column("next_attempt_at", String(32), index=True),
    Column("done_at", String(32)),
)
outcomes = Table(
    "outcomes", md,
    Column("patient_key", String(64), primary_key=True), Column("died", Integer),
    Column("recorded_at", String(32)), Column("source", String(64)),
)


def iso(dt: Optional[datetime] = None) -> str:
    dt = dt or datetime.now(timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_iso(s: Optional[str]) -> Optional[datetime]:
    return datetime.fromisoformat(s) if s else None


_AUDIT_LOCK = threading.Lock()
audit_log = logging.getLogger("icump.audit")  # main.py attaches a syslog handler when AUDIT_SYSLOG_HOST is set
GENESIS = "0" * 64


class Store:
    def __init__(self, url: str):
        kw: Dict[str, Any] = {"future": True}
        if url.startswith("sqlite"):
            kw["connect_args"] = {"check_same_thread": False}
            path = url.split("sqlite:///", 1)[-1]
            if path and path != ":memory:":
                from pathlib import Path
                Path(path).parent.mkdir(parents=True, exist_ok=True)
        else:
            kw["pool_pre_ping"] = True  # survive a database restart or a dropped connection
        self.engine = create_engine(url, **kw)
        md.create_all(self.engine)

    def close(self) -> None:
        self.engine.dispose()

    # -- patients ------------------------------------------------------------
    def upsert_patient(self, key: str, **fields) -> None:
        fields = {k: v for k, v in fields.items() if v not in (None, "")}
        fields["updated_at"] = iso()
        with self.engine.begin() as c:
            if c.execute(select(patients.c.key).where(patients.c.key == key)).first():
                c.execute(update(patients).where(patients.c.key == key).values(**fields))
            else:
                fields.setdefault("status", "active")
                fields.setdefault("admitted_at", iso())
                c.execute(insert(patients).values(key=key, **fields))

    def patient(self, key: str) -> Optional[Dict[str, Any]]:
        with self.engine.connect() as c:
            r = c.execute(select(patients).where(patients.c.key == key)).mappings().first()
            return dict(r) if r else None

    def find_patient(self, *, mrn: Optional[str] = None, fhir_id: Optional[str] = None) -> Optional[Dict]:
        cond = patients.c.mrn == mrn if mrn else patients.c.fhir_id == fhir_id
        with self.engine.connect() as c:
            r = c.execute(select(patients).where(cond)).mappings().first()
            return dict(r) if r else None

    def all_patients(self) -> List[Dict[str, Any]]:
        with self.engine.connect() as c:
            return [dict(r) for r in c.execute(select(patients)).mappings()]

    def census(self) -> List[Dict[str, Any]]:
        with self.engine.connect() as c:
            return [dict(r) for r in c.execute(
                select(patients).where(patients.c.status == "active").order_by(patients.c.unit, patients.c.bed)
            ).mappings()]

    def forget_patients(self, keys: List[str]) -> int:
        """Remove patients and everything scored for them (the audit trail is never touched).
        Used to replace the synthetic demo census; real patients are discharged, not forgotten."""
        if not keys:
            return 0
        with self.engine.begin() as c:
            for t in (measurements, assessments, alerts, outcomes):
                c.execute(delete(t).where(t.c.patient_key.in_(keys)))
            return c.execute(delete(patients).where(patients.c.key.in_(keys))).rowcount

    # -- measurements -------------------------------------------------------------
    def add_measurements(self, key: str, rows: List[Dict[str, Any]]) -> int:
        if not rows:
            return 0
        with self.engine.begin() as c:
            c.execute(insert(measurements), [{**r, "patient_key": key} for r in rows])
        return len(rows)

    def measurements(self, key: str, since: datetime) -> List[Dict[str, Any]]:
        with self.engine.connect() as c:
            return [dict(r) for r in c.execute(
                select(measurements).where(and_(measurements.c.patient_key == key,
                                                measurements.c.at >= iso(since)))
                .order_by(measurements.c.at)).mappings()]

    def prune(self, older_than: datetime) -> int:
        with self.engine.begin() as c:
            c.execute(delete(outbox).where(and_(outbox.c.status == "sent", outbox.c.done_at < iso(older_than))))
            return c.execute(delete(measurements).where(measurements.c.at < iso(older_than))).rowcount

    # -- outbox ------------------------------------------------------------------------
    def outbox_add(self, kind: str, payload: Dict[str, Any]) -> int:
        now = iso()
        with self.engine.begin() as c:
            return c.execute(insert(outbox).values(kind=kind, payload=json.dumps(payload, default=str),
                                                   status="pending", attempts=0, created_at=now,
                                                   next_attempt_at=now)).inserted_primary_key[0]

    def outbox_due(self, now: Optional[datetime] = None, limit: int = 50) -> List[Dict[str, Any]]:
        """Pending messages whose retry time has come: alarms first, then oldest first."""
        with self.engine.connect() as c:
            rows = c.execute(select(outbox).where(and_(outbox.c.status == "pending",
                                                       outbox.c.next_attempt_at <= iso(now)))
                             .order_by((outbox.c.kind != "pcd04"), outbox.c.id).limit(limit)).mappings()
            return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]

    def outbox_done(self, item_id: int, status: str = "sent", error: Optional[str] = None) -> None:
        with self.engine.begin() as c:
            c.execute(update(outbox).where(outbox.c.id == item_id)
                      .values(status=status, done_at=iso(), last_error=error))

    def outbox_retry(self, item_id: int, error: str, at: datetime) -> None:
        with self.engine.begin() as c:
            c.execute(update(outbox).where(outbox.c.id == item_id)
                      .values(attempts=outbox.c.attempts + 1, last_error=error[:2000], next_attempt_at=iso(at)))

    def outbox_depth(self) -> int:
        with self.engine.connect() as c:
            return c.execute(select(func.count()).select_from(outbox).where(outbox.c.status == "pending")).scalar()

    # -- assessments -------------------------------------------------------------
    def add_assessment(self, key: str, as_of: datetime, result: Dict[str, Any]) -> int:
        model, shadow = result.get("model") or {}, result.get("_shadow") or {}
        news2 = next((s["score"] for s in result["assessment"]["scores"]
                      if s["key"] == "news2" and s["computable"]), None)
        sofa = next((s["score"] for s in result["assessment"]["scores"]
                     if s["key"] == "sofa" and s["computable"]), None)
        public = {k: v for k, v in result.items() if not k.startswith("_")}
        with self.engine.begin() as c:
            return c.execute(insert(assessments).values(
                patient_key=key, created_at=iso(), as_of=iso(as_of), tier=result["tier"],
                mortality=model.get("probability"), news2=news2, sofa=sofa, summary=result["summary"],
                model_version=model.get("model_version"), input_hash=result["input_hash"],
                shadow_mortality=shadow.get("probability"), shadow_model_version=shadow.get("model_version"),
                payload=json.dumps(public, default=str))).inserted_primary_key[0]

    def latest_assessment(self, key: str) -> Optional[Dict[str, Any]]:
        with self.engine.connect() as c:
            r = c.execute(select(assessments).where(assessments.c.patient_key == key)
                          .order_by(assessments.c.as_of.desc(), assessments.c.id.desc()).limit(1)).mappings().first()
        if not r:
            return None
        d = dict(r)
        d["payload"] = json.loads(d["payload"])
        return d

    def assessment_series(self, key: str, since: datetime) -> List[Dict[str, Any]]:
        cols = [assessments.c.as_of, assessments.c.tier, assessments.c.mortality, assessments.c.news2,
                assessments.c.sofa]
        with self.engine.connect() as c:
            return [dict(r) for r in c.execute(
                select(*cols).where(and_(assessments.c.patient_key == key, assessments.c.as_of >= iso(since)))
                .order_by(assessments.c.as_of)).mappings()]

    def all_assessments(self, since: datetime) -> List[Dict[str, Any]]:
        cols = [assessments.c.patient_key, assessments.c.as_of, assessments.c.tier, assessments.c.mortality,
                assessments.c.shadow_mortality, assessments.c.payload]
        with self.engine.connect() as c:
            return [dict(r) for r in c.execute(select(*cols).where(assessments.c.created_at >= iso(since)))
                    .mappings()]

    # -- alerts ----------------------------------------------------------------
    def open_alert(self, key: str) -> Optional[Dict[str, Any]]:
        with self.engine.connect() as c:
            r = c.execute(select(alerts).where(and_(alerts.c.patient_key == key,
                                                    alerts.c.status.in_(["active", "acknowledged"])))
                          .order_by(alerts.c.created_at.desc()).limit(1)).mappings().first()
        return self._alert(r)

    @staticmethod
    def _alert(r) -> Optional[Dict[str, Any]]:
        if not r:
            return None
        d = dict(r)
        for k in ("created_at", "last_sent_at", "acknowledged_at", "resolved_at"):
            d[k] = parse_iso(d[k])
        return d

    def create_alert(self, key: str, tier: str, reason_code: str, summary: str) -> Dict[str, Any]:
        aid = str(uuid.uuid4())
        now = iso()
        with self.engine.begin() as c:
            c.execute(insert(alerts).values(id=aid, patient_key=key, tier=tier, reason_code=reason_code,
                                            summary=summary, status="active", created_at=now, last_sent_at=now,
                                            escalation_level=0, lower_streak=0))
        return self.alert(aid)

    def alert(self, aid: str) -> Optional[Dict[str, Any]]:
        with self.engine.connect() as c:
            return self._alert(c.execute(select(alerts).where(alerts.c.id == aid)).mappings().first())

    def update_alert(self, aid: str, **fields) -> None:
        for k, v in list(fields.items()):
            if isinstance(v, datetime):
                fields[k] = iso(v)
        with self.engine.begin() as c:
            c.execute(update(alerts).where(alerts.c.id == aid).values(**fields))

    def alerts(self, status: Optional[List[str]] = None, key: Optional[str] = None,
               limit: int = 200) -> List[Dict[str, Any]]:
        q = select(alerts)
        if status:
            q = q.where(alerts.c.status.in_(status))
        if key:
            q = q.where(alerts.c.patient_key == key)
        with self.engine.connect() as c:
            return [self._alert(r) for r in c.execute(q.order_by(alerts.c.created_at.desc()).limit(limit)).mappings()]

    # -- audit ---------------------------------------------------------------------
    @staticmethod
    def _chain(prev: str, row: Dict[str, Any]) -> str:
        body = json.dumps({k: row[k] for k in ("ts", "actor", "action", "entity", "outcome", "detail")},
                          sort_keys=True)
        return hashlib.sha256((prev + body).encode()).hexdigest()

    def audit(self, actor: str, action: str, entity: str = "", outcome: str = "ok",
              detail: Optional[Dict[str, Any]] = None) -> None:
        row = {"ts": iso(), "actor": actor, "action": action, "entity": entity, "outcome": outcome,
               "detail": json.dumps(detail or {}, sort_keys=True, default=str)}
        # read-previous-then-append must be atomic, or concurrent writers fork the chain:
        # a lock within this process, and a transaction-scoped advisory lock across replicas
        with _AUDIT_LOCK, self.engine.begin() as c:
            if c.dialect.name == "postgresql":
                c.execute(sql_text("SELECT pg_advisory_xact_lock(4242)"))
            prev = c.execute(select(audit.c.hash).order_by(audit.c.seq.desc()).limit(1)).scalar() or GENESIS
            h = self._chain(prev, row)
            c.execute(insert(audit).values(**row, prev_hash=prev, hash=h))
        audit_log.info(json.dumps({**row, "hash": h}, sort_keys=True))  # SIEM copy (IF-12), if configured

    def audit_tail(self, n: int = 100) -> List[Dict[str, Any]]:
        with self.engine.connect() as c:
            return [dict(r) for r in c.execute(select(audit).order_by(audit.c.seq.desc()).limit(n)).mappings()]

    def verify_audit(self) -> Dict[str, Any]:
        prev, n = GENESIS, 0
        with self.engine.connect() as c:
            for r in c.execute(select(audit).order_by(audit.c.seq)).mappings():
                if r["prev_hash"] != prev or self._chain(prev, dict(r)) != r["hash"]:
                    return {"intact": False, "rows_checked": n, "broken_at_seq": r["seq"]}
                prev, n = r["hash"], n + 1
        return {"intact": True, "rows_checked": n, "head": prev}

    # -- review queue & feedback -----------------------------------------------------
    def to_review(self, source: str, reason: str, raw: str) -> None:
        with self.engine.begin() as c:
            c.execute(insert(review_queue).values(received_at=iso(), source=source, reason=reason, raw=raw[:20000]))

    def review_items(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self.engine.connect() as c:
            return [dict(r) for r in c.execute(select(review_queue).order_by(review_queue.c.id.desc())
                                               .limit(limit)).mappings()]

    def add_feedback(self, card_id: str, outcome: str, reason: str, raw: Dict[str, Any]) -> None:
        with self.engine.begin() as c:
            c.execute(insert(cds_feedback).values(received_at=iso(), card_id=card_id, outcome=outcome,
                                                  override_reason=reason, raw=json.dumps(raw)))

    # -- outcomes (from the nightly Bulk Data export, IF-11) -------------------------
    def record_outcome(self, key: str, died: bool, source: str) -> None:
        with self.engine.begin() as c:
            c.execute(delete(outcomes).where(outcomes.c.patient_key == key))
            c.execute(insert(outcomes).values(patient_key=key, died=int(died), recorded_at=iso(), source=source))

    def outcomes(self) -> Dict[str, int]:
        with self.engine.connect() as c:
            return {r.patient_key: r.died for r in c.execute(select(outcomes))}

    def counts(self) -> Dict[str, int]:
        with self.engine.connect() as c:
            return {
                "patients_active": c.execute(select(func.count()).select_from(patients)
                                             .where(patients.c.status == "active")).scalar(),
                "assessments": c.execute(select(func.count()).select_from(assessments)).scalar(),
                "alerts_open": c.execute(select(func.count()).select_from(alerts)
                                         .where(alerts.c.status.in_(["active", "acknowledged"]))).scalar(),
                "alerts_total": c.execute(select(func.count()).select_from(alerts)).scalar(),
                "review_queue": c.execute(select(func.count()).select_from(review_queue)).scalar(),
                "cds_feedback": c.execute(select(func.count()).select_from(cds_feedback)).scalar(),
                "outbox_pending": c.execute(select(func.count()).select_from(outbox)
                                            .where(outbox.c.status == "pending")).scalar(),
            }
