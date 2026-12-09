"""
Alert policy — when a result should interrupt a clinician, and how hard.

Pure functions, no I/O: given the evaluation and the patient's alert state, return a
decision. That makes every alerting behaviour unit-testable and reviewable.

Tiers
  none       nothing to show beyond the chart
  watch      shown on the worklist and as an info card; never paged
  urgent     paged to the assigned nurse (IHE ACM PCD-04); warning card
  emergency  paged and escalated immediately; critical card

Controls against alert fatigue
  * suppression — while an alert is active, the same or a lower tier is never re-sent;
  * hysteresis  — an alert resolves only after ALERT_RESOLVE_AFTER consecutive
                  lower-tier assessments, so a value hovering at a threshold
                  does not flap;
  * escalation  — an unacknowledged alert climbs nurse → charge nurse → rapid-response
                  team every ALERT_ESCALATE_MINUTES.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

TIERS = ["none", "watch", "urgent", "emergency"]
RANK = {t: i for i, t in enumerate(TIERS)}


@dataclass(frozen=True)
class PolicyConfig:
    mortality_watch: float = 0.15
    mortality_urgent: float = 0.30
    mortality_emergency: float = 0.50
    suppress_minutes: int = 60
    resolve_after: int = 2
    escalate_minutes: int = 2
    max_escalation: int = 2
    min_current_vitals: int = 3     # fewer current core vital signs and no rule firing = "not assessed"

    @classmethod
    def from_settings(cls, s) -> "PolicyConfig":
        return cls(s.ALERT_MORTALITY_WATCH, s.ALERT_MORTALITY_URGENT, s.ALERT_MORTALITY_EMERGENCY,
                   s.ALERT_SUPPRESS_MINUTES, s.ALERT_RESOLVE_AFTER, s.ALERT_ESCALATE_MINUTES,
                   s.ALERT_MAX_ESCALATION, s.ALERT_MIN_CURRENT_VITALS)


def _score(scores: List[Dict[str, Any]], key: str) -> Optional[Dict[str, Any]]:
    for s in scores:
        if s.get("key") == key and s.get("computable"):
            return s
    return None


def max_tier(*tiers: str) -> str:
    return max(tiers, key=lambda t: RANK[t]) if tiers else "none"


def compute_tier(evaluation: Dict[str, Any], cfg: PolicyConfig) -> Tuple[str, List[Dict[str, str]]]:
    """Tier plus the reasons that produced it (most severe first)."""
    reasons: List[Tuple[str, str, str]] = []  # (tier, code, text)
    scores = evaluation["assessment"]["scores"]
    snap = evaluation.get("snapshot", {})

    news2 = _score(scores, "news2")
    if news2:
        v = news2["score"]
        if v >= 7:
            reasons.append(("emergency", "news2-emergency", f"NEWS2 {v}"))
        elif v >= 5:
            reasons.append(("urgent", "news2-urgent", f"NEWS2 {v}"))
        elif v >= 1:
            reasons.append(("watch", "news2-low", f"NEWS2 {v}"))
        red = [c["name"] for c in news2.get("components", []) if c.get("points") == 3]
        if red and v < 7:
            reasons.append(("urgent", "news2-red", f"NEWS2 red score: {', '.join(red)}"))

    qsofa = _score(scores, "qsofa")
    if qsofa and qsofa["score"] >= 2:
        reasons.append(("urgent", "sepsis-screen", f"qSOFA {qsofa['score']}"))

    lac = snap.get("lactate")
    if lac is not None and lac >= 4:
        reasons.append(("urgent", "lactate-high", f"lactate {lac:g} mmol/L"))
    elif lac is not None and lac >= 2:
        reasons.append(("watch", "lactate-raised", f"lactate {lac:g} mmol/L"))

    mp = snap.get("map")
    if mp is None and snap.get("sbp") is not None and snap.get("dbp") is not None:
        mp = (snap["sbp"] + 2 * snap["dbp"]) / 3
    if mp is not None and mp < 65:
        reasons.append(("urgent", "hypotension", f"MAP {mp:.0f} mmHg"))

    pf = _score(scores, "pf_ratio")
    if pf and pf["score"] <= 200:
        reasons.append(("watch", "hypoxaemia", f"PaO2/FiO2 {pf['score']:.0f}"))

    aki = _score(scores, "kdigo_aki")
    if aki and aki["score"] >= 2:
        reasons.append(("watch", "aki", f"KDIGO AKI stage {aki['score']}"))

    model = evaluation.get("model")
    if model:
        p = model["probability"]
        pct = f"estimated mortality {p:.0%}"
        if p >= cfg.mortality_emergency:
            reasons.append(("emergency", "mortality-risk", pct))
        elif p >= cfg.mortality_urgent:
            reasons.append(("urgent", "mortality-risk", pct))
        elif p >= cfg.mortality_watch:
            reasons.append(("watch", "mortality-risk", pct))

    tier = max_tier("none", *[r[0] for r in reasons])

    # A rising NEWS2 raises the tier by one step (never straight to emergency).
    for t in (evaluation.get("trends") or {}).get("trends", []):
        if t.get("key") == "news2_trend" and t.get("computable"):
            series = t.get("series") or []
            if len(series) >= 2 and series[-1]["news2"] - series[0]["news2"] >= 3:
                bumped = TIERS[min(RANK[tier] + 1, RANK["urgent"])] if RANK[tier] < RANK["urgent"] else tier
                reasons.append((bumped, "news2-rising",
                                f"NEWS2 {series[0]['news2']}→{series[-1]['news2']} over "
                                f"{series[-1]['hours'] - series[0]['hours']:.0f} h"))
                tier = max_tier(tier, bumped)

    ordered = sorted(reasons, key=lambda r: -RANK[r[0]])
    return tier, [{"tier": r[0], "code": r[1], "text": r[2]} for r in ordered]


@dataclass
class Decision:
    action: str                     # "none" | "raise" | "upgrade" | "keep" | "resolve"
    tier: str
    notify: bool                    # send to the alarm communication manager now
    reason: str


def decide(active: Optional[Dict[str, Any]], tier: str, lower_streak: int, now: datetime,
           cfg: PolicyConfig) -> Decision:
    """Decide what to do with the patient's alert given the new tier.

    ``active`` is the open alert (status active or acknowledged) or None.
    ``lower_streak`` counts consecutive assessments, including this one, whose tier is
    below the active alert's tier.
    """
    pageable = RANK[tier] >= RANK["urgent"]
    if active is None:
        if pageable:
            return Decision("raise", tier, True, f"new {tier} alert")
        return Decision("none", tier, False, "below paging threshold")

    a_tier = active["tier"]
    if RANK[tier] > RANK[a_tier]:
        return Decision("upgrade", tier, True, f"{a_tier} → {tier}")
    if RANK[tier] == RANK[a_tier]:
        return Decision("keep", a_tier, False, "suppressed: same tier already active")
    if lower_streak >= cfg.resolve_after:
        return Decision("resolve", tier, False, f"{lower_streak} consecutive assessments below {a_tier}")
    return Decision("keep", a_tier, False, f"hysteresis: {lower_streak}/{cfg.resolve_after} below {a_tier}")


def escalation_due(alert: Dict[str, Any], now: datetime, cfg: PolicyConfig) -> bool:
    """True if an unacknowledged alert should climb to the next escalation level."""
    if alert.get("status") != "active" or alert.get("escalation_level", 0) >= cfg.max_escalation:
        return False
    last = alert.get("last_sent_at")
    return bool(last and now - last >= timedelta(minutes=cfg.escalate_minutes))


ESCALATION_TARGETS = ["assigned nurse", "charge nurse", "rapid-response team"]
