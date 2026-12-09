"""
HL7 v2 messages for IF-04 (interface engine <-> ICU-MP).

In:  ORU^R01 (IHE PCD-01 device data, LIS results) and ADT^A01/A02/A03/A08.
Out: ACK (original mode) and ORU^R40 alert reports (IHE ACM PCD-04).

Parsing is dependency-free and tolerant: segments split on CR (LF accepted), encoding
characters read from MSH-1/MSH-2, escape sequences decoded. ORU OBX segments become
FHIR-shaped Observation dicts so the same mapping code (fhir/mapping.py) serves both the
FHIR and the HL7 v2 paths.

PCD-04 layout follows IHE PCD Technical Framework Vol. 2 (Report Alert). Field usage for
alert priority and state varies between alarm-manager vendors: validate the generated
messages with the site's ACM and the IHE Gazelle PCD tools during integration testing.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional


class HL7Error(ValueError):
    pass


@dataclass
class Message:
    segments: List[List[str]]
    field_sep: str = "|"
    comp: str = "^"
    rep: str = "~"
    esc: str = "\\"
    sub: str = "&"

    # -- access ------------------------------------------------------------
    def all(self, name: str) -> List[List[str]]:
        return [s for s in self.segments if s and s[0] == name]

    def seg(self, name: str) -> Optional[List[str]]:
        found = self.all(name)
        return found[0] if found else None

    def f(self, seg: Optional[List[str]], n: int) -> str:
        """Field n (1-based, HL7 numbering). parse() stores MSH-1 as its own element,
        so MSH-n and every other segment's field n both sit at index n."""
        if seg is None:
            return ""
        return seg[n] if n < len(seg) else ""

    def c(self, value: str, n: int) -> str:
        """Component n (1-based) of a field value, unescaped; first repetition."""
        first = value.split(self.rep)[0]
        parts = first.split(self.comp)
        return self.unescape(parts[n - 1]) if n - 1 < len(parts) else ""

    def unescape(self, s: str) -> str:
        e = self.esc
        return (s.replace(f"{e}F{e}", self.field_sep).replace(f"{e}S{e}", self.comp)
                 .replace(f"{e}T{e}", self.sub).replace(f"{e}R{e}", self.rep)
                 .replace(f"{e}E{e}", e))

    # -- header ------------------------------------------------------------
    @property
    def msh(self) -> List[str]:
        return self.seg("MSH") or []

    @property
    def type(self) -> str:
        t = self.f(self.msh, 9)
        return f"{self.c(t, 1)}^{self.c(t, 2)}"

    @property
    def control_id(self) -> str:
        return self.f(self.msh, 10)

    @property
    def version(self) -> str:
        return self.f(self.msh, 12)


def parse(raw: str) -> Message:
    text = raw.strip("\x0b\x1c\r\n ")
    lines = [l for l in text.replace("\r\n", "\r").replace("\n", "\r").split("\r") if l.strip()]
    if not lines or not lines[0].startswith("MSH"):
        raise HL7Error("message must start with an MSH segment")
    fs = lines[0][3]
    enc = lines[0][4:8]
    if len(enc) < 4:
        raise HL7Error("MSH-2 encoding characters missing")
    comp, rep, esc, sub = enc[0], enc[1], enc[2], enc[3]
    segments = []
    for l in lines:
        parts = l.split(fs)
        if parts[0] == "MSH":
            parts = ["MSH", fs] + parts[1:]  # MSH-1 is the separator itself
        segments.append(parts)
    return Message(segments, fs, comp, rep, esc, sub)


def hl7_ts(s: str) -> Optional[datetime]:
    """HL7 DTM (YYYYMMDDHHMM[SS[.S]][+/-ZZZZ]) -> aware datetime (UTC if no offset)."""
    s = (s or "").strip()
    if len(s) < 8:
        return None
    tz = timezone.utc
    for sign in ("+", "-"):
        if sign in s[8:]:
            i = s.index(sign, 8)
            off = s[i + 1:]
            mins = int(off[:2]) * 60 + int(off[2:4] or 0)
            tz = timezone(timedelta(minutes=mins if sign == "+" else -mins))
            s = s[:i]
            break
    s = s.split(".")[0]
    fmt = {8: "%Y%m%d", 10: "%Y%m%d%H", 12: "%Y%m%d%H%M", 14: "%Y%m%d%H%M%S"}.get(len(s))
    if not fmt:
        return None
    return datetime.strptime(s, fmt).replace(tzinfo=tz).astimezone(timezone.utc)


def now_ts() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S+0000")


# ---------------------------------------------------------------------------
# Content extraction
# ---------------------------------------------------------------------------
@dataclass
class PatientId:
    mrn: str
    birth_date: Optional[str] = None
    sex: Optional[str] = None
    family: str = ""
    given: str = ""
    unit: str = ""
    bed: str = ""
    visit: str = ""
    observations: List[Dict[str, Any]] = field(default_factory=list)


_SYS = {"LN": "http://loinc.org", "MDC": "urn:iso:std:iso:11073:10101", "SCT": "http://snomed.info/sct"}
_STATUS = {"F": "final", "C": "corrected", "P": "preliminary", "R": "preliminary", "X": "cancelled",
           "D": "entered-in-error", "W": "entered-in-error", "A": "amended"}


def patient(msg: Message) -> PatientId:
    pid, pv1 = msg.seg("PID"), msg.seg("PV1")
    if pid is None:
        raise HL7Error("PID segment missing")
    mrn = msg.c(msg.f(pid, 3), 1)
    if not mrn:
        raise HL7Error("PID-3 patient identifier missing")
    dob = msg.f(pid, 7)
    birth = f"{dob[:4]}-{dob[4:6]}-{dob[6:8]}" if len(dob) >= 8 else None
    loc = msg.f(pv1, 3) if pv1 else ""
    return PatientId(mrn=mrn, birth_date=birth, sex={"M": "male", "F": "female"}.get(msg.f(pid, 8)),
                     family=msg.c(msg.f(pid, 5), 1), given=msg.c(msg.f(pid, 5), 2),
                     unit=msg.c(loc, 1), bed=msg.c(loc, 3) or msg.c(loc, 2),
                     visit=msg.c(msg.f(pv1, 19), 1) if pv1 else "")


def observations(msg: Message) -> List[Dict[str, Any]]:
    """OBX segments -> FHIR-shaped Observation dicts (numeric values only)."""
    out = []
    obr = msg.seg("OBR")
    obr_time = hl7_ts(msg.f(obr, 7)) if obr else None
    for obx in msg.all("OBX"):
        vtype = msg.f(obx, 2)
        if vtype not in ("NM", "SN", ""):
            # CWE/ST device settings are kept only as ventilation hints
            pass
        code_field = msg.f(obx, 3)
        code, text, system = msg.c(code_field, 1), msg.c(code_field, 2), msg.c(code_field, 3)
        raw_val = msg.f(obx, 5)
        value = None
        if vtype in ("NM", "SN", ""):
            v = msg.c(raw_val, 2) if vtype == "SN" else msg.c(raw_val, 1)
            try:
                value = float(v)
            except ValueError:
                value = None
        unit_field = msg.f(obx, 6)
        unit = msg.c(unit_field, 1)
        unit_sys = msg.c(unit_field, 3)
        if unit_sys.upper() == "MDC" and msg.c(unit_field, 2):
            unit = msg.c(unit_field, 2)  # MDC_DIM_* reference id
        at = hl7_ts(msg.f(obx, 14)) or obr_time or hl7_ts(msg.f(msg.msh, 7))
        sysurl = _SYS.get(system.upper(), system)
        coding = [{"system": sysurl, "code": code, "display": text}]
        if system.upper() == "MDC" and text.startswith("MDC_"):
            coding.append({"system": sysurl, "code": text})
        o = {
            "resourceType": "Observation",
            "status": _STATUS.get(msg.f(obx, 11), "final"),
            "code": {"coding": coding, "text": text},
            "effectiveDateTime": at.isoformat() if at else None,
            "_source": f"HL7:{msg.control_id}#OBX-{msg.f(obx, 1) or len(out) + 1}",
        }
        if value is not None:
            o["valueQuantity"] = {"value": value, "code": unit, "unit": unit}
        out.append(o)
    return out


# ---------------------------------------------------------------------------
# Outbound
# ---------------------------------------------------------------------------
def ack(msg: Optional[Message], code: str = "AA", text: str = "", *, app: str = "ICU-MP",
        facility: str = "HOSPITAL") -> str:
    """Original-mode acknowledgement (AA accept, AE error, AR reject)."""
    if msg is not None:
        h = msg.msh
        recv_app, recv_fac = msg.f(h, 3), msg.f(h, 4)
        ctrl, ver = msg.control_id, msg.version or "2.5.1"
        trig = msg.c(msg.f(h, 9), 2)
    else:
        recv_app = recv_fac = ctrl = trig = ""
        ver = "2.5.1"
    segs = [
        f"MSH|^~\\&|{app}|{facility}|{recv_app}|{recv_fac}|{now_ts()}||ACK^{trig}^ACK|{uuid.uuid4().hex[:20]}|P|{ver}",
        f"MSA|{code}|{ctrl}" + (f"|{_esc(text)}" if text else ""),
    ]
    return "\r".join(segs) + "\r"


def _esc(s: str) -> str:
    return (s.replace("\\", "\\E\\").replace("|", "\\F\\").replace("^", "\\S\\")
             .replace("&", "\\T\\").replace("~", "\\R\\"))


_PRIORITY = {"emergency": "PH", "urgent": "PM", "watch": "PL"}


def pcd04_alert(*, alert_id: str, mrn: str, unit: str, bed: str, tier: str, reason: str, summary: str,
                escalation_target: str, app: str = "ICU-MP", facility: str = "HOSPITAL",
                status: str = "start") -> str:
    """ORU^R40 Report Alert (IHE ACM PCD-04)."""
    ts = now_ts()
    segs = [
        f"MSH|^~\\&|{app}|{facility}|ACM|{facility}|{ts}||ORU^R40^ORU_R40|{uuid.uuid4().hex[:20]}|P|2.6|||AL|NE||UNICODE UTF-8|||IHE_PCD_ACM_001^IHE PCD^1.3.6.1.4.1.19376.1.6.4.4.1^ISO",
        f"PID|||{_esc(mrn)}^^^{facility}^MR",
        f"PV1||I|{_esc(unit)}^^{_esc(bed)}",
        f"OBR|1|{alert_id}^{app}||196616^MDC_EVT_ALARM^MDC|||{ts}",
        f"OBX|1|ST|196616^MDC_EVT_ALARM^MDC|1.0.0.1|{_esc(reason)}||||||F|||{ts}",
        f"OBX|2|ST|68481^MDC_ATTR_EVENT_PHASE^MDC|1.0.0.2|{status}||||||F",
        f"OBX|3|ST|68482^MDC_ATTR_ALARM_STATE^MDC|1.0.0.3|active||||||F",
        f"OBX|4|ST|68483^MDC_ATTR_ALARM_INACTIVATION_STATE^MDC|1.0.0.4|enabled||||||F",
        f"OBX|5|ST|0^ICU-MP_ALERT_TIER^99ICUMP|1.0.0.5|{tier}|||{_PRIORITY.get(tier, 'PL')}~SP|||F",
        f"OBX|6|ST|0^ICU-MP_ALERT_TEXT^99ICUMP|1.0.0.6|{_esc(summary[:200])}||||||F",
        f"OBX|7|ST|0^ICU-MP_ESCALATION_TARGET^99ICUMP|1.0.0.7|{_esc(escalation_target)}||||||F",
    ]
    return "\r".join(segs) + "\r"
