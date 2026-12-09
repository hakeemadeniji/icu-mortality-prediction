"""
Guideline library — fixed, versioned, cited action text per alert reason.

This replaces version 1's "knowledge retrieval" and "clinical guidelines" agents: a
deterministic table is reviewable by the clinical safety officer line by line, never
invents text, and costs nothing per call. Local protocols override these defaults by
editing this table (bump LIBRARY_VERSION; the version is stamped on every result).
"""

from __future__ import annotations

from typing import Dict, List

LIBRARY_VERSION = "2026.12.1"

GUIDELINES: Dict[str, Dict[str, str]] = {
    "news2-emergency": {
        "title": "NEWS2 ≥ 7",
        "action": "Emergency assessment by a team with critical-care competencies; continuous monitoring "
                  "of vital signs; consider transfer to a higher level of care.",
        "source": "Royal College of Physicians. National Early Warning Score (NEWS) 2, 2017.",
    },
    "news2-urgent": {
        "title": "NEWS2 5–6",
        "action": "Urgent review by a clinician competent in acute illness; monitor vital signs at least hourly.",
        "source": "Royal College of Physicians. National Early Warning Score (NEWS) 2, 2017.",
    },
    "news2-red": {
        "title": "Single NEWS2 parameter scoring 3",
        "action": "Urgent ward-based review by a clinician to decide on the change in monitoring or escalation.",
        "source": "Royal College of Physicians. National Early Warning Score (NEWS) 2, 2017.",
    },
    "news2-rising": {
        "title": "NEWS2 rising",
        "action": "Increase the frequency of observations and identify the cause of the deterioration.",
        "source": "Royal College of Physicians. National Early Warning Score (NEWS) 2, 2017.",
    },
    "sepsis-screen": {
        "title": "qSOFA ≥ 2",
        "action": "Assess for sepsis now. If sepsis is probable or shock is present, give antimicrobials within "
                  "1 hour after cultures; if sepsis is possible without shock, complete the assessment and give "
                  "antimicrobials within 3 hours if concern persists. Measure lactate.",
        "source": "Evans L, et al. Surviving Sepsis Campaign international guidelines 2021. Crit Care Med 2021.",
    },
    "lactate-high": {
        "title": "Lactate ≥ 4 mmol/L",
        "action": "Treat as possible septic shock: start resuscitation per protocol and re-measure lactate to "
                  "guide it.",
        "source": "Evans L, et al. Surviving Sepsis Campaign international guidelines 2021. Crit Care Med 2021.",
    },
    "hypotension": {
        "title": "MAP < 65 mmHg",
        "action": "In septic shock target an initial MAP of 65 mmHg; prefer norepinephrine as first-line vasopressor.",
        "source": "Evans L, et al. Surviving Sepsis Campaign international guidelines 2021. Crit Care Med 2021.",
    },
    "hypoxaemia": {
        "title": "PaO2/FiO2 ≤ 200",
        "action": "Review oxygenation and ventilatory support; assess for ARDS (Berlin definition).",
        "source": "ARDS Definition Task Force. Acute respiratory distress syndrome: the Berlin Definition. "
                  "JAMA 2012.",
    },
    "aki": {
        "title": "KDIGO AKI stage ≥ 2",
        "action": "Review volume status and perfusion pressure, stop nephrotoxins where possible, monitor urine "
                  "output and creatinine; consider nephrology input.",
        "source": "KDIGO Clinical Practice Guideline for Acute Kidney Injury, 2012.",
    },
    "mortality-risk": {
        "title": "High estimated mortality risk",
        "action": "Senior clinician review of the treatment plan; where appropriate, review goals of care with "
                  "the patient or family. The estimate supports, never replaces, clinical judgement.",
        "source": "ICU-MP model card (docs/MODEL_CARD.md).",
    },
}


def actions_for(reason_codes: List[str]) -> List[Dict[str, str]]:
    seen, out = set(), []
    for code in reason_codes:
        if code in GUIDELINES and code not in seen:
            seen.add(code)
            out.append({"code": code, **GUIDELINES[code]})
    return out
