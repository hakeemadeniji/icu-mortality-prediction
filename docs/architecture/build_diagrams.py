"""
Build the ICU-MP 2.0 architecture diagrams (SVG) and the architecture page.

    python docs/architecture/build_diagrams.py

Writes, next to this file:
    hospital-integration.svg   Figure 1 - how the module plugs into a hospital
    module-internals.svg       Figure 2 - the deterministic pipeline inside it
    alert-sequence.svg         Figure 3 - one deterioration, bedside to response
    index.html                 the three figures + interface catalogue (page.html template)

Every arrow carries the interoperability standard used on that link. Versions are
the ones current in December 2026 (see the Sources list on the page).
"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from svgkit import BODY, INK, LINE, MUTED, Canvas, legend, wrap  # noqa: E402

C = [80, 440, 800, 1160, 1520]  # five-column grid inside the hospital zone
CW = 300


# ---------------------------------------------------------------------------
# Figure 1 - integration with the hospital's existing systems
# ---------------------------------------------------------------------------
def figure_integration() -> str:
    W, H = 2560, 1400
    c = Canvas(W, H, "ICU-MP 2.0 integration with hospital systems: every link labelled with its standard")
    c.text(40, 56, "ICU-MP 2.0 — integration with the existing hospital systems", 32, 700, INK)
    c.text(40, 90,
           "Every arrow is labelled with the interoperability standard used on that link. The EHR stays the "
           "system of record: ICU-MP reads, scores and proposes; clinicians decide; nothing is ordered automatically.",
           15, 400, BODY)

    c.zone(40, 120, 1860, 1140, "Hospital network — one HIPAA covered entity, one security and audit domain")
    c.text(1935, 146, "External parties — outside the hospital network", 13, 700, MUTED)

    # Row 1 - devices
    c.box(C[0], 170, CW, 112, "src", "Bedside monitors & ventilators",
          bullets=["Physiologic monitors, ventilators and infusion pumps at every ICU bed"])
    c.box(C[1], 170, CW, 112, "src", "Point-of-care analysers",
          bullets=["Bedside blood gas, lactate and glucose testing"])
    # Row 2 - source systems
    c.box(C[0], 390, CW, 130, "src", "Medical device integration gateway",
          bullets=["Binds each device to its bed and patient; nurse validates before charting"])
    c.box(C[1], 390, CW, 130, "src", "Laboratory information system",
          bullets=["Chemistry, haematology, arterial blood gases"])
    c.box(C[2], 390, CW, 130, "src", "ADT / registration",
          bullets=["Admit, transfer, discharge; master patient index"])

    c.arrow([(230, 282), (230, 390)])
    c.label(246, 302, 180, "IEEE 11073 SDC or the vendor's device protocol")
    c.arrow([(590, 282), (590, 390)])
    c.label(606, 302, 180, "CLSI POCT1-A2 through the POC data manager")

    # Interface engine
    c.box(C[0], 700, 1020, 86, "engine", "Interface engine — HL7 v2 messaging hub ⇄ FHIR R4 router",
          bullets=["Routes every message, translates codes (LOINC, IEEE 11073 MDC, SNOMED CT) and reconciles "
                   "patient identity against the master patient index"])
    c.arrow([(230, 520), (230, 700)])
    c.label(246, 548, 186, "IHE PCD-01: HL7 v2.6 ORU^R01 with IEEE 11073-10101 (MDC) codes, every 1–5 min")
    c.arrow([(590, 520), (590, 700)])
    c.label(606, 566, 180, "HL7 v2.5.1 ORU^R01 — LOINC codes, UCUM units")
    c.arrow([(950, 520), (950, 700)])
    c.label(966, 566, 150, "HL7 v2.5.1 ADT^A01 / A02 / A03 / A08")

    # ICU-MP module
    c.box(1160, 170, 660, 320, "module", "ICU-MP 2.0 — ICU mortality & deterioration risk module",
          sub="New module · deterministic, locked and versioned · no generative AI, no per-call cost",
          numbered=True, bullets=[
              "Ingest — FHIR Subscription notifications, HL7 v2 (MLLP) feed, FHIR reads on demand",
              "Normalize — LOINC and IEEE 11073 MDC codes → 26 features; UCUM unit conversion; "
              "plausibility and staleness checks",
              "Score — 11 published scores (SOFA, APACHE II, SAPS II, NEWS2 …), trends and a calibrated "
              "mortality model",
              "Decide — alert policy: tiers, hysteresis, suppression windows, escalation",
              "Explain — exact per-feature contributions and cited guideline actions",
              "Record — FHIR write-back with Provenance; AuditEvent for every read and write",
          ], body_size=14,
          footer="Runs on hospital premises · PostgreSQL state store · design target: new measurement to "
                 "updated risk in under 2 s (p95)")
    # IE <-> module (both directions)
    c.arrow([(1100, 728), (1130, 728), (1130, 300), (1160, 300)], both=True)
    c.label(822, 176, 292,
            "MLLP over TLS, both ways. In: copy of PCD-01 vitals and ADT for ICU units (sub-minute path). "
            "Out: IHE ACM PCD-04 ORU^R40 alert reports")

    # EHR
    c.box(1160, 680, 660, 210, "core", "EHR / EMR — system of record",
          sub="Certified health IT: US Core FHIR API, SMART authorization server, CDS Hooks client",
          bullets=[
              "Holds the chart: nurse-validated vitals, labs, ADT, eMAR (vasopressors), problem list",
              "Notifies ICU-MP of new results and stores every ICU-MP output with its Provenance",
              "Shows ICU-MP cards and the embedded app inside the ICU workflow",
              "Releases results to the patient portal and transfer partners after clinician review",
          ], body_size=14)
    c.arrow([(1100, 765), (1160, 765)])
    c.label(925, 800, 200, "Results and ADT filed to the chart (HL7 v2.5.1)")

    # EHR <-> module gap
    c.arrow([(1196, 680), (1196, 490)])
    c.arrow([(1232, 490), (1232, 680)])
    c.label(1262, 502, 552,
            "↑ To the module: FHIR Subscription notifications (Subscriptions R5 Backport 1.1.0, rest-hook) "
            "on new vital-sign and lab Observations; reads through the US Core 6.1+ API (Patient, Encounter, "
            "Observation, Condition, MedicationAdministration) authorized by SMART Backend Services 2.2.0 "
            "(client credentials + signed JWT, system/*.rs scopes)\n"
            "↓ To the EHR: FHIR R4 create — RiskAssessment, score Observations, Flag, Task (acknowledge), "
            "each with a Provenance naming ICU-MP and the model version; CDS Hooks 2.0.1 service answers "
            "patient-view with cards", size=12.2, bold=True)

    # Bottom row - where alerts and results land
    yb = 1010
    c.box(C[0], yb, CW, 130, "src", "Alarm communication manager",
          bullets=["Routes, escalates and tracks acknowledgement of clinical alerts"])
    c.box(C[1], yb, CW, 130, "src", "Nurse & rapid-response handhelds",
          bullets=["Secure phones and pagers carried by the care team"])
    c.box(C[2], yb, CW, 130, "people", "ICU care team at the bedside",
          bullets=["Nurse, intensivist, rapid-response team decide and act — the module never acts on its own"])
    c.box(C[3], yb, CW, 130, "src", "Clinician workstations",
          bullets=["EHR flowsheet, CDS cards and the embedded ICU-MP app"])
    c.box(C[4], yb, CW, 130, "src", "Data warehouse & AI governance",
          bullets=["Quality team, sepsis program and the model-monitoring committee"])

    c.arrow([(230, 786), (230, yb)])
    c.label(246, 840, 270,
            "IHE ACM PCD-04 ORU^R40 forwarded to the ACM (PCD-05 status back: planned)")
    c.arrow([(380, 1075), (440, 1075)])
    c.label(260, 1158, 250, "IHE ACM PCD-06 to the assigned nurse; escalates to the rapid-response team "
                            "if not accepted in 2 min")
    c.arrow([(740, 1075), (800, 1075)])
    c.label(626, 1158, 240, "Alert with patient, tier and top drivers; accept or escalate (PCD-07)")
    c.arrow([(1160, 1075), (1100, 1075)])
    c.label(1000, 1158, 240, "Reviews scores, trends and drivers inside the chart")
    c.arrow([(1200, 890), (1200, yb)])
    c.label(1216, 912, 262, "CDS Hooks 2.0.1 cards + SMART App Launch 2.2.0 embedded app (EHR launch, PKCE)")
    c.arrow([(1785, 890), (1785, yb)])
    c.label(1494, 908, 275, "FHIR Bulk Data 2.0 $export (nightly site job, ICU Group): outcomes to ICU-MP "
                            "for calibration and drift review")

    # External parties
    xe, xl, wl = 2225, 1922, 286

    def ext(y, h, title, text):
        c.box(xe, y, 290, max(h, 116), "ext", title, bullets=[text])

    def on_line(y, text, x=xl, w=wl):
        rows = wrap(text, w - 16, 12.5)
        hh = len(rows) * 12.5 * 1.3 + 11
        c.label(x, y - hh / 2, w, text)

    ext(170, 96, "Tele-ICU command centre", "Remote intensivists and nurses covering several ICUs")
    c.arrow([(1820, 218), (xe, 218)])
    on_line(218, "OpenID Connect sign-in via the hospital IdP, over site-to-site VPN: "
                 "the ICU-MP web app's risk-sorted unit worklist")

    ext(310, 110, "Device manufacturer (ICU-MP)", "Post-market surveillance, support and signed model updates")
    c.arrow([(1820, 365), (xe, 365)], both=True)
    on_line(365, "HTTPS (TLS 1.3): de-identified performance metrics out — no PHI; signed model "
                 "releases in, only as the FDA PCCP allows")

    ext(480, 96, "FDA", "Medical device reports and post-market oversight")
    c.arrow([(2370, 426), (2370, 480)])
    c.label(2060, 434, 300, "Manufacturer eMDR (21 CFR 803); hospital MedWatch 3500A")

    ext(640, 104, "Health information exchange (TEFCA QHIN)",
        "Outside records: prior problems, medications, advance directives")
    c.arrow([(xe, 700), (1820, 700)])
    on_line(700, "IHE XCA document query → C-CDA R2.1 (USCDI), reconciled into the chart by clinicians")

    ext(790, 96, "Receiving hospital / transfer centre", "When the patient is transferred")
    c.arrow([(1820, 840), (xe, 840)])
    on_line(840, "Transfer summary: C-CDA R2.1 or FHIR US Core with the latest RiskAssessment, "
                 "via TEFCA or Direct secure messaging")

    ext(930, 104, "Patient & family", "Patient portal and apps of the patient's choice")
    c.arrow([(1820, 870), (1862, 870), (1862, 985), (xe, 985)])
    on_line(985, "US Core Patient Access API (SMART) and portal: results released after clinician "
                 "review; no automated risk alerts to patients")

    ext(1085, 110, "Research & external-validation partners", "Academic consortia and ICU registries")
    c.arrow([(1820, 1110), (1880, 1110), (1880, 1150), (xe, 1150)])
    on_line(1150, "De-identified extracts (HIPAA Safe Harbor or expert determination) under IRB "
                  "approval and a data use agreement")

    legend(c, 40, 1292, [
        ("module", "New module (ICU-MP 2.0)"), ("core", "Core clinical system"),
        ("engine", "Interface engine"), ("src", "Source & department systems"),
        ("people", "People who decide"), ("ext", "External parties"),
        ("arrow", "data flow — the label is the standard used"),
    ])
    footer = ("Cross-cutting controls on every link: TLS 1.2+ (1.3 preferred) · users sign in through the hospital "
              "identity provider (OpenID Connect 1.0 + MFA) · least-privilege SMART scopes · every read and write "
              "logged as a FHIR AuditEvent to the SIEM (45 CFR 164.312(b)) · ICU-MP runs on hospital premises in a "
              "segmented clinical network zone · PHI leaves the hospital only through the EHR's own exchange "
              "channels, never from ICU-MP.")
    c.lines(40, 1350, wrap(footer, W - 80, 13.5), size=13.5, fill=MUTED)
    return c.svg()


# ---------------------------------------------------------------------------
# Figure 2 - inside the module
# ---------------------------------------------------------------------------
def figure_internals() -> str:
    W, H = 2400, 950
    c = Canvas(W, H, "Inside ICU-MP 2.0: a six-stage deterministic pipeline from a new measurement to a "
                     "recorded, explained risk")
    c.text(40, 56, "Inside ICU-MP 2.0 — from a new measurement to a recorded, explained risk", 32, 700, INK)
    c.text(40, 90, "Six deterministic stages replace the 21 LLM agents of version 1. Same inputs, same "
                   "outputs, every time: each result carries the engine and model version that produced it.",
           15, 400, BODY)

    # Inputs
    ins = [
        ("FHIR Subscription notification", "Subscriptions R5 Backport 1.1.0, rest-hook",
         "Fires when the EHR files a vital sign or lab"),
        ("HL7 v2 feed over MLLP/TLS", "IHE PCD-01 ORU^R01 · ADT A01/A02/A03/A08",
         "Sub-minute device data from the interface engine"),
        ("FHIR read", "US Core 6.1+ · SMART Backend Services",
         "History, problems, vasopressors on demand"),
        ("CDS Hooks request", "patient-view with prefetch", "A clinician opens the chart"),
    ]
    for i, (t, s, b) in enumerate(ins):
        y = 150 + i * 134
        c.box(40, y, 330, 124, "core", t, sub=s, bullets=[b], title_size=15.5)
        c.arrow([(370, y + 62), (410, y + 62)], sw=2.0)
    c.add(f'<line x1="410" y1="212" x2="410" y2="614" stroke="{LINE}" stroke-width="2.2"/>')
    c.arrow([(410, 355), (450, 355)])

    stages = [
        ("Ingest & match", ["Verify sender and token", "Match patient and ICU encounter",
                            "De-duplicate; ACK within 1 s", "Unmatched messages go to review"]),
        ("Normalize", ["LOINC / MDC code → feature", "UCUM conversion (°F→°C, µmol/L→mg/dL)",
                       "Plausibility ranges, staleness windows", "Worst value in the scoring window"]),
        ("Score", ["11 published scores", "NEWS2 trend, lactate clearance",
                   "Calibrated mortality model (locked)", "Challenger model in shadow mode"]),
        ("Decide", ["Tier: watch · urgent · emergency", "Hysteresis: re-arm only after recovery",
                    "Suppression window per patient", "Escalate if not acknowledged"]),
        ("Explain", ["Exact per-feature log-odds contributions", "Score components that fired",
                     "Guideline actions with citations", "Missing-data warnings"]),
        ("Deliver & record", ["FHIR write-back with Provenance", "CDS Hooks card",
                              "PCD-04 alert (urgent and above)", "AuditEvent for every step"]),
    ]
    sx = [450 + i * 272 for i in range(6)]
    for i, (t, bl) in enumerate(stages):
        c.box(sx[i], 220, 230, 270, "stage", f"{i + 1}  {t}", bullets=bl, title_size=17, body_size=14.5)
        if i < 5:
            c.arrow([(sx[i] + 230, 355), (sx[i + 1], 355)])

    stores = [
        ("Review queue", None, "Unmatched or malformed messages for the interface analyst"),
        ("Patient state store", "PostgreSQL", "Rolling 72-hour window per ICU encounter"),
        ("Model registry", "SHA-256 pinned", "Model card, validation report, PCCP change log"),
        ("Alert state", None, "Open alerts, timers and acknowledgements"),
        ("Guideline library", "versioned, cited", "Fixed action text per alert reason"),
        ("Audit log", "append-only, hash-chained", "Exported as FHIR AuditEvent"),
    ]
    for i, (t, s, b) in enumerate(stores):
        c.box(sx[i], 570, 230, 130, "store", t, sub=s, bullets=[b], title_size=15.5)
        c.arrow([(sx[i] + 115, 490), (sx[i] + 115, 570)], both=True, sw=1.8)

    # Monitor band
    c.box(450, 770, 1590, 100, "store", "Performance monitor & governance report",
          bullets=["Outcomes arrive from the site's Bulk Data $export job; computes AUROC, Brier and calibration "
                   "on known outcomes, drift (PSI) of the estimate, input missingness and alert burden. Subgroup "
                   "gaps (sex, age, ethnicity) in the validation harness. Changes ship only as new locked versions (PCCP)."])
    c.arrow([(sx[2] + 115, 770), (sx[2] + 115, 700)], dash="7 5")
    c.label(sx[2] + 130, 718, 380, "New model version only after governance sign-off", size=12)

    # Outputs
    outs = [
        ("EHR FHIR API", "RiskAssessment, Observation, Flag, Task + Provenance"),
        ("EHR CDS Hooks client", "Cards: info / warning / critical, link to the app"),
        ("Interface engine → ACM", "IHE ACM PCD-04 ORU^R40 alert report"),
        ("Clinician app (SMART)", "Patient view and unit worklist"),
        ("Security operations", "FHIR AuditEvent API + syslog to the SIEM"),
    ]
    c.add(f'<line x1="2075" y1="196" x2="2075" y2="676" stroke="{LINE}" stroke-width="2.2"/>')
    c.add(f'<line x1="2040" y1="355" x2="2075" y2="355" stroke="{LINE}" stroke-width="2.2"/>')
    for i, (t, b) in enumerate(outs):
        y = 150 + i * 120
        c.box(2110, y, 260, 96, "core", t, bullets=[b], title_size=15.5)
        c.arrow([(2075, y + 46), (2110, y + 46)], sw=2.0)

    c.text(40, 920, "Latency targets (design, to be verified in site acceptance testing): ACK < 1 s · new "
                    "measurement to updated risk < 2 s at p95 · CDS Hooks response < 500 ms · alert to "
                    "handheld < 10 s.", 13.5, 400, MUTED)
    return c.svg()


# ---------------------------------------------------------------------------
# Figure 3 - one deterioration event, end to end
# ---------------------------------------------------------------------------
def figure_sequence() -> str:
    lanes = ["Bedside monitor", "Device gateway", "Interface engine", "ICU-MP 2.0", "EHR",
             "Alarm comms manager", "Nurse / RRT"]
    kinds = ["src", "src", "engine", "module", "core", "src", "people"]
    X = [330 + i * 330 for i in range(7)]
    W, H = 2500, 1330
    c = Canvas(W, H, "Sequence of one deterioration alert, from bedside monitor to nurse response and "
                     "outcome feedback")
    c.text(40, 56, "One deterioration, end to end — from a falling blood pressure to a bedside response", 32, 700, INK)
    c.text(40, 90, "Message order for an URGENT alert. Times are design targets measured from the "
                   "monitor reading; the device gateway's own validation delay varies by vendor.", 15, 400, BODY)

    for x, name, k in zip(X, lanes, kinds):
        c.box(x - 135, 120, 270, 52, k, name, title_size=16, center=True)
        c.add(f'<line x1="{x}" y1="172" x2="{x}" y2="@@END@@" stroke="#94a3b8" '
              f'stroke-width="1.6" stroke-dasharray="6 6"/>')
    c.text(40, 150, "Time", 14, 700, MUTED)

    y = 236

    def msg(a, b, text, t=None, dash=None, dy=70):
        nonlocal y
        xa, xb = X[a], X[b]
        c.arrow([(xa, y), (xb, y)], dash=dash)
        w = abs(xb - xa) - 30
        rows = wrap(text, w, 13.5)
        mid = (xa + xb) / 2
        ty = y - 10 - (len(rows) - 1) * 17
        for r in rows:
            c.text_bg(mid, ty, r)
            ty += 17
        if t:
            c.text(40, y + 5, t, 13.5, 700, MUTED)
        y += dy + (len(rows) - 1) * 17

    def note(lane, text, t=None, h=80, w=560, kind="stage"):
        nonlocal y
        x = X[lane] - w / 2
        bottom = c.box(x, y - 22, w, None, kind, text, title_size=13.5, center=True)
        if t:
            c.text(40, y + 5, t, 13.5, 700, MUTED)
        y = bottom + 52

    msg(0, 1, "Periodic vitals (IEEE 11073 SDC): MAP 58, HR 128, RR 28", "0 s")
    msg(1, 2, "IHE PCD-01 ORU^R01, device bound to bed 12", "≈ 5–60 s")
    msg(2, 4, "ORU^R01 to the flowsheet — nurse validates", dy=62)
    msg(2, 3, "MLLP copy (ICU units only)", dy=56)
    msg(3, 2, "ACK (AA)", "+ < 1 s")
    note(3, "Normalize → score → policy: NEWS2 7 (up 3 in 2 h), SOFA cardiovascular 2, mortality 31 % "
            "→ tier URGENT", "+ < 2 s", h=78, w=520)
    msg(3, 4, "FHIR create: RiskAssessment, Observations, Flag, Task + Provenance")
    msg(3, 5, "IHE ACM PCD-04 ORU^R40 alert report (routed through the interface engine)")
    msg(5, 6, "PCD-06: alert to the assigned nurse's phone", "+ < 10 s")
    msg(6, 5, "Accept (PCD-07)", dy=62)
    msg(6, 3, "Acknowledge in ICU-MP (PCD-05 from the ACM: planned) → escalation timer stops")
    note(5, "Not accepted in 2 min → escalate to the charge nurse, then the rapid-response team "
            "(configurable per unit)", h=78, w=560, kind="store")
    msg(6, 4, "Opens the patient's chart", dy=62)
    msg(4, 3, "CDS Hooks patient-view (prefetch: vitals, labs, problems)", dy=62)
    msg(3, 4, "Card — critical: urgent review, rising NEWS2, hypotension · link to the ICU-MP app",
        "+ < 500 ms")
    msg(6, 4, "SMART EHR launch of the ICU-MP app: drivers, trend, guideline actions")
    msg(6, 4, "Documents assessment and plan — the clinician decides; ICU-MP never orders", dy=78)
    msg(4, 3, "Outcome at discharge (site Bulk Data $export → ICU-MP outcomes API) → calibration, drift",
        "days later", dash="8 6")
    c.h = int(y + 10)
    return c.svg().replace("@@END@@", str(int(y - 30)))


def main() -> None:
    figs = {
        "hospital-integration.svg": figure_integration(),
        "module-internals.svg": figure_internals(),
        "alert-sequence.svg": figure_sequence(),
    }
    for name, svg in figs.items():
        (HERE / name).write_text(svg, encoding="utf-8")
        print("wrote", name)

    tpl = (HERE / "page.html").read_text(encoding="utf-8")
    page = (tpl.replace("<!--FIG1-->", figs["hospital-integration.svg"])
               .replace("<!--FIG2-->", figs["module-internals.svg"])
               .replace("<!--FIG3-->", figs["alert-sequence.svg"]))
    (HERE / "index.html").write_text(page, encoding="utf-8")
    print("wrote index.html")


if __name__ == "__main__":
    if "--svg-only" in sys.argv:
        for fn, name in ((figure_integration, "hospital-integration.svg"),
                         (figure_internals, "module-internals.svg"),
                         (figure_sequence, "alert-sequence.svg")):
            (HERE / name).write_text(fn(), encoding="utf-8")
            print("wrote", name)
    else:
        main()
