"""
FHIR R4 (US Core) resources -> engine snapshot, with provenance and data-quality report.

Rules (documented because they change the scores):
  * Vital signs use the LATEST value no older than VITALS_STALE_HOURS (real-time
    early warning is defined on current observations).
  * Labs use the WORST value in the last LABS_WINDOW_HOURS (SOFA, APACHE II and SAPS II
    are defined on the worst value in 24 h); direction per feature in terminology.FEATURES.
  * Urine output is summed over 24 h and only used if the charted span covers >= 20 h.
  * Observations with status entered-in-error / cancelled are excluded. Preliminary
    (unverified) results ARE used — bedside-device data arrive unverified by design (IHE
    PCD-01 OBX-11 = R) — and are counted as "unvalidated" in the quality report; the
    engine's plausibility ranges flag artefacts.
  * Every value used is traceable to its source reference (RiskAssessment.basis).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from fhir import terminology as term

EXCLUDED_STATUS = {"entered-in-error", "cancelled", "registered", "unknown"}


def parse_dt(s: Optional[str]) -> Optional[datetime]:
    """FHIR dateTime/instant/date -> aware UTC datetime."""
    if not s:
        return None
    try:
        if len(s) == 10:  # date only
            d = date.fromisoformat(s)
            return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


@dataclass
class Measurement:
    feature: str
    value: float
    at: datetime
    source: str            # e.g. "Observation/123" or "HL7:MSGCTRL#OBX-4"
    unit: str = ""


@dataclass
class Quality:
    mapped: int = 0
    excluded_status: int = 0
    unvalidated: int = 0
    unmapped_codes: List[str] = field(default_factory=list)
    unit_rejected: List[str] = field(default_factory=list)
    stale: List[str] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "mapped_observations": self.mapped,
            "excluded_by_status": self.excluded_status,
            "unvalidated_used": self.unvalidated,
            "unmapped_codes": sorted(set(self.unmapped_codes))[:25],
            "unit_rejected": self.unit_rejected[:25],
            "stale": self.stale,
            "missing": self.missing,
            "notes": self.notes,
        }


# ---------------------------------------------------------------------------
# Observations -> measurements
# ---------------------------------------------------------------------------
def _obs_time(o: Dict[str, Any]) -> Optional[datetime]:
    return (parse_dt(o.get("effectiveDateTime"))
            or parse_dt((o.get("effectivePeriod") or {}).get("start"))
            or parse_dt(o.get("effectiveInstant"))
            or parse_dt(o.get("issued")))


def _value(o: Dict[str, Any]) -> Tuple[Optional[float], str]:
    q = o.get("valueQuantity")
    if isinstance(q, dict) and q.get("value") is not None:
        return float(q["value"]), str(q.get("code") or q.get("unit") or "")
    if o.get("valueInteger") is not None:
        return float(o["valueInteger"]), ""
    if o.get("valueDecimal") is not None:  # not R4 Observation, but seen in the wild
        return float(o["valueDecimal"]), ""
    return None, ""


def _codings(cc: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return list((cc or {}).get("coding") or [])


def _match(cc: Optional[Dict[str, Any]]) -> Optional[str]:
    for c in _codings(cc):
        f = term.feature_for(c.get("system"), c.get("code"), c.get("display"))
        if f:
            return f
    return None


def measurements_from_observations(observations: Iterable[Dict[str, Any]],
                                   q: Optional[Quality] = None) -> List[Measurement]:
    q = q or Quality()
    out: List[Measurement] = []
    for o in observations:
        if o.get("resourceType") != "Observation":
            continue
        if (o.get("status") or "final") in EXCLUDED_STATUS:
            q.excluded_status += 1
            continue
        at = _obs_time(o)
        ref = f"Observation/{o.get('id')}" if o.get("id") else (o.get("_source") or "Observation")
        if at is None:
            q.notes.append(f"{ref}: no effective time, ignored")
            continue
        codes = {c.get("code") for c in _codings(o.get("code"))}
        parts: List[Tuple[Optional[str], Dict[str, Any], str]] = []
        if codes & term.BP_PANEL_LOINC:
            for comp in o.get("component") or []:
                parts.append((_match(comp.get("code")), comp, ref))
        else:
            parts.append((_match(o.get("code")), o, ref))
        for feature, holder, src in parts:
            if feature is None:
                for c in _codings(holder.get("code")):
                    q.unmapped_codes.append(f"{c.get('system', '?')}|{c.get('code')}")
                continue
            val, unit = _value(holder)
            if val is None:
                continue
            conv = term.to_engine_unit(feature, val, unit)
            if conv is None:
                q.unit_rejected.append(f"{src}: {feature} in '{unit}'")
                continue
            out.append(Measurement(feature, conv, at, src, unit))
            q.mapped += 1
            if o.get("status") == "preliminary":
                q.unvalidated += 1
        # device hint: ventilator observations imply mechanical ventilation
        for c in _codings(o.get("code")):
            if any(h in (c.get("code") or "") + (c.get("display") or "") for h in term.MDC_VENTILATION_HINTS):
                out.append(Measurement("_ventilated", 1.0, at, ref))
    return out


# ---------------------------------------------------------------------------
# Measurements + context -> snapshot
# ---------------------------------------------------------------------------
def _age(birth: Optional[str], as_of: datetime) -> Optional[float]:
    b = parse_dt(birth)
    if not b:
        return None
    years = as_of.year - b.year - ((as_of.month, as_of.day) < (b.month, b.day))
    return float(years)


def _is_active_med(m: Dict[str, Any], as_of: datetime) -> bool:
    status = m.get("status")
    if status == "in-progress":
        return True
    if status != "completed":
        return False
    end = parse_dt((m.get("effectivePeriod") or {}).get("end")) or parse_dt(m.get("effectiveDateTime"))
    return bool(end and as_of - end <= timedelta(hours=1))


def _is_vasopressor(m: Dict[str, Any]) -> bool:
    cc = m.get("medicationCodeableConcept") or {}
    for c in _codings(cc):
        if c.get("system") == term.RXNORM and c.get("code") in term.VASOPRESSOR_RXNORM:
            return True
    text = " ".join([cc.get("text") or ""] + [c.get("display") or "" for c in _codings(cc)]).lower()
    return any(w in text for w in term.VASOPRESSOR_WORDS)


def build_snapshot(measurements: List[Measurement], as_of: datetime, *,
                   patient: Optional[Dict[str, Any]] = None,
                   conditions: Iterable[Dict[str, Any]] = (),
                   medication_administrations: Iterable[Dict[str, Any]] = (),
                   procedures: Iterable[Dict[str, Any]] = (),
                   vitals_stale_hours: float = 4.0, labs_window_hours: float = 24.0,
                   q: Optional[Quality] = None) -> Tuple[Dict[str, Any], Dict[str, str], Quality]:
    """Return (snapshot, basis {feature: source ref}, quality)."""
    q = q or Quality()
    snap: Dict[str, Any] = {}
    basis: Dict[str, str] = {}
    by_feature: Dict[str, List[Measurement]] = {}
    for m in measurements:
        if m.at <= as_of + timedelta(minutes=5):  # ignore future-dated values
            by_feature.setdefault(m.feature, []).append(m)

    for feat, fdef in term.FEATURES.items():
        ms = sorted(by_feature.get(feat, []), key=lambda m: m.at)
        if not ms:
            continue
        if fdef.kind == "vital":
            fresh = [m for m in ms if as_of - m.at <= timedelta(hours=vitals_stale_hours)]
            if not fresh:
                q.stale.append(f"{feat} (last {ms[-1].at.isoformat()})")
                continue
            chosen = fresh[-1]
        else:
            win = [m for m in ms if as_of - m.at <= timedelta(hours=labs_window_hours)]
            if not win:
                q.stale.append(f"{feat} (last {ms[-1].at.isoformat()})")
                continue
            if fdef.worst == "sum":
                span_h = (as_of - win[0].at).total_seconds() / 3600
                if span_h < 20:
                    q.notes.append(f"urine output charted over {span_h:.0f} h only; not used")
                    continue
                snap[feat] = round(sum(m.value for m in win), 1)
                basis[feat] = win[-1].source
                continue
            if fdef.worst == "max":
                chosen = max(win, key=lambda m: m.value)
            elif fdef.worst == "min":
                chosen = min(win, key=lambda m: m.value)
            else:
                chosen = win[-1]
        snap[feat] = round(chosen.value, 3)
        basis[feat] = chosen.source

    # Oxygen
    o2_flow = snap.pop("o2_flow", None)
    if snap.get("fio2") is not None or o2_flow is not None:
        snap["on_supplemental_o2"] = bool((snap.get("fio2") or 0.21) > 0.21 or (o2_flow or 0) > 0)
    if any(m.feature == "_ventilated" and as_of - m.at <= timedelta(hours=vitals_stale_hours)
           for m in measurements):
        snap["mechanical_ventilation"] = True

    # Patient
    if patient:
        age = _age(patient.get("birthDate"), as_of)
        if age is not None:
            snap["age"] = age
        g = (patient.get("gender") or "").lower()
        if g in ("male", "female"):
            snap["sex"] = "M" if g == "male" else "F"

    # Conditions -> chronic-health flags (problem list; clinician confirms)
    for c in conditions:
        status = {x.get("code") for x in _codings(c.get("clinicalStatus"))}
        if status and not status & {"active", "recurrence", "relapse"}:
            continue
        for coding in _codings(c.get("code")):
            code = (coding.get("code") or "").upper()
            for flag, prefixes in term.ICD10_FLAGS.items():
                if coding.get("system") == term.ICD10CM and code.startswith(prefixes):
                    snap[flag] = True
                    basis.setdefault(flag, f"Condition/{c.get('id')}")

    # Vasopressors
    meds = [m for m in medication_administrations if _is_active_med(m, as_of) and _is_vasopressor(m)]
    if meds:
        snap["vasopressors"] = True
        basis["vasopressors"] = f"MedicationAdministration/{meds[0].get('id')}"

    # Ventilation procedure
    for p in procedures:
        if p.get("status") == "in-progress" and any(
                c.get("code") in term.VENTILATION_SNOMED for c in _codings(p.get("code"))):
            snap["mechanical_ventilation"] = True
            basis.setdefault("mechanical_ventilation", f"Procedure/{p.get('id')}")

    for key in ("heart_rate", "resp_rate", "sbp", "temperature", "spo2", "gcs", "lactate",
                "creatinine", "platelets", "bilirubin"):
        if key not in snap:
            q.missing.append(key)
    return snap, basis, q


def timepoints(measurements: List[Measurement], as_of: datetime, hours: int = 12,
               step: int = 1, **kw) -> List[Dict[str, Any]]:
    """Hourly snapshots over the last ``hours`` for trend scoring (NEWS2 trajectory, lactate)."""
    out = []
    start = as_of - timedelta(hours=hours)
    for h in range(0, hours + 1, step):
        t = start + timedelta(hours=h)
        prior = [m for m in measurements if m.at <= t]
        if not prior:
            continue
        snap, _, _ = build_snapshot(prior, t, vitals_stale_hours=kw.get("vitals_stale_hours", 4.0),
                                    labs_window_hours=kw.get("labs_window_hours", 24.0))
        if snap:
            out.append({"hours": float(h), "at": t.isoformat(), "snapshot": snap})
    return out


# ---------------------------------------------------------------------------
# Bundle convenience
# ---------------------------------------------------------------------------
def split_bundle(bundle_or_list: Any) -> Dict[str, List[Dict[str, Any]]]:
    """Group the resources of a Bundle (or list / list of Bundles) by type."""
    items: List[Dict[str, Any]] = []

    def add(x):
        if isinstance(x, list):
            for y in x:
                add(y)
        elif isinstance(x, dict) and x.get("resourceType") == "Bundle":
            for e in x.get("entry") or []:
                if e.get("resource"):
                    add(e["resource"])
        elif isinstance(x, dict) and x.get("resourceType"):
            items.append(x)

    add(bundle_or_list)
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for r in items:
        groups.setdefault(r["resourceType"], []).append(r)
    return groups


def snapshot_from_bundle(bundle: Any, as_of: Optional[datetime] = None, **kw):
    """One-call mapping used by CDS Hooks prefetch and the SMART app."""
    g = split_bundle(bundle)
    q = Quality()
    ms = measurements_from_observations(g.get("Observation", []), q)
    if as_of is None:
        # Never later than now: vendor sandboxes (and mis-keyed charts) contain future-dated
        # observations (Oracle Health's open sandbox has some in 2029 and 2099); taking the maximum
        # unclamped moved "now" into the future and made every real vital sign stale.
        now = datetime.now(timezone.utc)
        as_of = min(max([m.at for m in ms if m.at <= now + timedelta(minutes=5)], default=now), now)
    patient = (g.get("Patient") or [None])[0]
    snap, basis, q = build_snapshot(
        ms, as_of, patient=patient, conditions=g.get("Condition", []),
        medication_administrations=g.get("MedicationAdministration", []),
        procedures=g.get("Procedure", []), q=q, **kw)
    tps = timepoints(ms, as_of, **kw)
    return {"snapshot": snap, "basis": basis, "quality": q.as_dict(), "timepoints": tps,
            "as_of": as_of, "patient": patient, "measurements": ms,
            "encounter": (g.get("Encounter") or [None])[0]}
