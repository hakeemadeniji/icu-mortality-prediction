"""
Terminology: which coded observation feeds which engine feature, and in what unit.

Two code systems arrive in practice:
  * LOINC — from the EHR's US Core FHIR API and from the LIS (HL7 v2 OBX-3 "LN").
  * IEEE 11073-10101 (MDC) — from bedside devices via IHE PCD-01 (OBX-3 "MDC").
    MDC terms are matched by their reference identifier (e.g. MDC_PULS_OXIM_SAT_O2),
    which is stable across vendors; numeric codes are accepted where listed.

Units are UCUM. Every conversion into the engine's unit is explicit below; a value
whose unit cannot be converted is rejected (never silently assumed).

SITE ACTION: the terminology review at go-live confirms that the site's local codes
map to the entries here (add local codes to LOCAL_CODES) and that units arrive in UCUM.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, Optional, Tuple

LOINC = "http://loinc.org"
SNOMED = "http://snomed.info/sct"
RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"
ICD10CM = "http://hl7.org/fhir/sid/icd-10-cm"
UCUM = "http://unitsofmeasure.org"
MDC = "urn:iso:std:iso:11073:10101"


@dataclass(frozen=True)
class FeatureDef:
    feature: str            # engine snapshot field
    unit: str               # engine unit (UCUM)
    kind: str               # "vital" | "lab" | "neuro" | "output"
    worst: str              # reduction in the labs window: "max" | "min" | "sum" | "latest"


FEATURES: Dict[str, FeatureDef] = {
    "heart_rate": FeatureDef("heart_rate", "/min", "vital", "max"),
    "resp_rate": FeatureDef("resp_rate", "/min", "vital", "max"),
    "sbp": FeatureDef("sbp", "mm[Hg]", "vital", "min"),
    "dbp": FeatureDef("dbp", "mm[Hg]", "vital", "min"),
    "map": FeatureDef("map", "mm[Hg]", "vital", "min"),
    "temperature": FeatureDef("temperature", "Cel", "vital", "latest"),
    "spo2": FeatureDef("spo2", "%", "vital", "min"),
    "fio2": FeatureDef("fio2", "1", "vital", "max"),
    "o2_flow": FeatureDef("o2_flow", "L/min", "vital", "max"),
    "gcs": FeatureDef("gcs", "{score}", "neuro", "min"),
    "wbc": FeatureDef("wbc", "10*3/uL", "lab", "max"),
    "platelets": FeatureDef("platelets", "10*3/uL", "lab", "min"),
    "bilirubin": FeatureDef("bilirubin", "mg/dL", "lab", "max"),
    "creatinine": FeatureDef("creatinine", "mg/dL", "lab", "max"),
    "bun": FeatureDef("bun", "mg/dL", "lab", "max"),
    "lactate": FeatureDef("lactate", "mmol/L", "lab", "max"),
    "pao2": FeatureDef("pao2", "mm[Hg]", "lab", "min"),
    "paco2": FeatureDef("paco2", "mm[Hg]", "lab", "max"),
    "arterial_ph": FeatureDef("arterial_ph", "[pH]", "lab", "min"),
    "sodium": FeatureDef("sodium", "mmol/L", "lab", "latest"),
    "potassium": FeatureDef("potassium", "mmol/L", "lab", "latest"),
    "bicarbonate": FeatureDef("bicarbonate", "mmol/L", "lab", "min"),
    "hematocrit": FeatureDef("hematocrit", "%", "lab", "latest"),
    "urine_output_ml": FeatureDef("urine_output_ml", "mL", "output", "sum"),
}

# LOINC code -> feature.  Only codes we are confident of; extend via LOCAL_CODES.
LOINC_CODES: Dict[str, str] = {
    "8867-4": "heart_rate",        # Heart rate
    "9279-1": "resp_rate",         # Respiratory rate
    "8480-6": "sbp",               # Systolic blood pressure
    "8462-4": "dbp",               # Diastolic blood pressure
    "8478-0": "map",               # Mean blood pressure
    "8310-5": "temperature",       # Body temperature
    "8331-1": "temperature",       # Oral temperature (Oracle Health sends it beside 8310-5)
    "59408-5": "spo2",             # SpO2 by pulse oximetry
    "2708-6": "spo2",              # Oxygen saturation in arterial blood
    "3150-0": "fio2",              # Inhaled oxygen concentration
    "3151-8": "o2_flow",           # Inhaled oxygen flow rate
    "9269-2": "gcs",               # Glasgow coma score total
    "6690-2": "wbc",               # Leukocytes, automated count
    "26464-8": "wbc",              # Leukocytes in blood
    "777-3": "platelets",          # Platelets, automated count
    "26515-7": "platelets",        # Platelets in blood
    "1975-2": "bilirubin",         # Bilirubin.total, serum/plasma
    "2160-0": "creatinine",        # Creatinine, serum/plasma (mass)
    "14682-9": "creatinine",       # Creatinine, serum/plasma (moles)
    "3094-0": "bun",               # Urea nitrogen, serum/plasma
    "6299-2": "bun",               # Urea nitrogen, blood
    "2524-7": "lactate",           # Lactate, serum/plasma
    "32693-4": "lactate",          # Lactate, blood
    "2703-7": "pao2",              # Oxygen partial pressure, arterial
    "2019-8": "paco2",             # Carbon dioxide partial pressure, arterial
    "2744-1": "arterial_ph",       # pH of arterial blood
    "2951-2": "sodium",            # Sodium, serum/plasma
    "2947-0": "sodium",            # Sodium, blood
    "2823-3": "potassium",         # Potassium, serum/plasma
    "6298-4": "potassium",         # Potassium, blood
    "1963-8": "bicarbonate",       # Bicarbonate, serum/plasma
    "1960-4": "bicarbonate",       # Bicarbonate, arterial blood
    "4544-3": "hematocrit",        # Hematocrit, automated count
    "20570-8": "hematocrit",       # Hematocrit, blood
    "9187-6": "urine_output_ml",   # Urine output (volume)
}

# Blood-pressure panel: values arrive as components of one Observation.
BP_PANEL_LOINC = {"85354-9", "55284-4"}

# IEEE 11073-10101 reference identifiers (PCD-01 OBX-3 component 2) -> feature.
MDC_REFIDS: Dict[str, str] = {
    "MDC_ECG_HEART_RATE": "heart_rate",
    "MDC_PULS_OXIM_PULS_RATE": "heart_rate",
    "MDC_PULS_RATE": "heart_rate",
    "MDC_PULS_OXIM_SAT_O2": "spo2",
    "MDC_RESP_RATE": "resp_rate",
    "MDC_AWAY_RESP_RATE": "resp_rate",
    "MDC_PRESS_BLD_NONINV_SYS": "sbp",
    "MDC_PRESS_BLD_NONINV_DIA": "dbp",
    "MDC_PRESS_BLD_NONINV_MEAN": "map",
    "MDC_PRESS_BLD_ART_SYS": "sbp",
    "MDC_PRESS_BLD_ART_DIA": "dbp",
    "MDC_PRESS_BLD_ART_MEAN": "map",
    "MDC_PRESS_BLD_ART_ABP_SYS": "sbp",
    "MDC_PRESS_BLD_ART_ABP_DIA": "dbp",
    "MDC_PRESS_BLD_ART_ABP_MEAN": "map",
    "MDC_TEMP_BODY": "temperature",
    "MDC_TEMP_CORE": "temperature",
    "MDC_TEMP_BLD": "temperature",
    "MDC_VENT_CONC_AWAY_O2_INSP": "fio2",
    "MDC_CONC_AWAY_O2_INSP": "fio2",
}
# Numeric MDC codes seen on the wire, where we are confident of the mapping.
MDC_NUMERIC: Dict[str, str] = {
    "147842": "heart_rate",   # MDC_ECG_HEART_RATE
    "149530": "heart_rate",   # MDC_PULS_OXIM_PULS_RATE
    "150456": "spo2",         # MDC_PULS_OXIM_SAT_O2
    "151562": "resp_rate",    # MDC_RESP_RATE
    "150021": "sbp",          # MDC_PRESS_BLD_NONINV_SYS
    "150022": "dbp",          # MDC_PRESS_BLD_NONINV_DIA
    "150023": "map",          # MDC_PRESS_BLD_NONINV_MEAN
}
# MDC terms that indicate the patient is on a ventilator (presence is enough).
MDC_VENTILATION_HINTS = ("MDC_VENT_MODE", "MDC_VENT_RESP_RATE", "MDC_VENT_VOL_TIDAL")

# Site-specific local codes, filled in during the terminology review: {(system, code): feature}
LOCAL_CODES: Dict[Tuple[str, str], str] = {}

# Vasopressors / inotropes (RxNorm ingredient codes) -> SOFA cardiovascular support
VASOPRESSOR_RXNORM = {"7512": "norepinephrine", "3992": "epinephrine", "11149": "vasopressin",
                      "3628": "dopamine", "8163": "phenylephrine", "3616": "dobutamine"}
VASOPRESSOR_WORDS = tuple(VASOPRESSOR_RXNORM.values()) + ("noradrenaline", "adrenaline")

# Mechanical ventilation procedure (SNOMED CT)
VENTILATION_SNOMED = {"40617009", "243147009"}  # Artificial respiration; Controlled ventilation

# Chronic-health flags for APACHE II / SAPS II from ICD-10-CM prefixes. Coarse by design:
# the app shows them as "from problem list — confirm".
ICD10_FLAGS = {
    "metastatic_cancer": ("C77", "C78", "C79", "C80"),
    "hematologic_malignancy": tuple(f"C{n}" for n in range(81, 97)),
    "aids": ("B20",),
    "severe_comorbidity": ("K72", "K74.6", "N18.6", "I50.84", "D84", "Z94"),
}


def feature_for(system: Optional[str], code: Optional[str], display: Optional[str] = None) -> Optional[str]:
    """Return the engine feature for a coding, or None if unmapped."""
    if not code:
        return None
    code = code.strip()
    if (system or "", code) in LOCAL_CODES:
        return LOCAL_CODES[(system or "", code)]
    sysl = (system or "").lower()
    if sysl in (LOINC, "ln", "loinc"):
        return LOINC_CODES.get(code)
    if sysl in (MDC.lower(), "mdc") or code.startswith("MDC_") or (display or "").startswith("MDC_"):
        ref = code if code.startswith("MDC_") else (display or "")
        return MDC_REFIDS.get(ref) or MDC_NUMERIC.get(code)
    return None


# ---------------------------------------------------------------------------
# Units (UCUM) -> engine units
# ---------------------------------------------------------------------------
_IDENT = lambda v: v  # noqa: E731

# feature -> {source unit (lower-cased UCUM or common spelling): converter}
_CONVERSIONS: Dict[str, Dict[str, Callable[[float], float]]] = {
    "temperature": {"cel": _IDENT, "°c": _IDENT, "c": _IDENT, "degc": _IDENT,
                    "[degf]": lambda v: (v - 32.0) * 5.0 / 9.0, "°f": lambda v: (v - 32.0) * 5.0 / 9.0,
                    "degf": lambda v: (v - 32.0) * 5.0 / 9.0, "f": lambda v: (v - 32.0) * 5.0 / 9.0},
    "creatinine": {"mg/dl": _IDENT, "umol/l": lambda v: v / 88.42, "µmol/l": lambda v: v / 88.42},
    "bilirubin": {"mg/dl": _IDENT, "umol/l": lambda v: v / 17.1, "µmol/l": lambda v: v / 17.1},
    "bun": {"mg/dl": _IDENT, "mmol/l": lambda v: v * 2.801},
    "lactate": {"mmol/l": _IDENT, "meq/l": _IDENT, "mg/dl": lambda v: v / 9.008},
    "pao2": {"mm[hg]": _IDENT, "mmhg": _IDENT, "kpa": lambda v: v * 7.50062},
    "paco2": {"mm[hg]": _IDENT, "mmhg": _IDENT, "kpa": lambda v: v * 7.50062},
    "sbp": {"mm[hg]": _IDENT, "mmhg": _IDENT, "kpa": lambda v: v * 7.50062},
    "dbp": {"mm[hg]": _IDENT, "mmhg": _IDENT, "kpa": lambda v: v * 7.50062},
    "map": {"mm[hg]": _IDENT, "mmhg": _IDENT, "kpa": lambda v: v * 7.50062},
    "fio2": {"%": lambda v: v / 100.0, "1": _IDENT, "{fraction}": _IDENT, "": lambda v: v / 100.0 if v > 1 else v},
    "spo2": {"%": _IDENT, "1": lambda v: v * 100.0 if v <= 1 else v},
    "hematocrit": {"%": _IDENT, "1": lambda v: v * 100.0 if v <= 1 else v, "l/l": lambda v: v * 100.0},
    "wbc": {"10*3/ul": _IDENT, "10*9/l": _IDENT, "10^3/ul": _IDENT, "10^9/l": _IDENT,
            "k/ul": _IDENT, "/ul": lambda v: v / 1000.0, "/mm3": lambda v: v / 1000.0},
    "platelets": {"10*3/ul": _IDENT, "10*9/l": _IDENT, "10^3/ul": _IDENT, "10^9/l": _IDENT,
                  "k/ul": _IDENT, "/ul": lambda v: v / 1000.0},
    "sodium": {"mmol/l": _IDENT, "meq/l": _IDENT},
    "potassium": {"mmol/l": _IDENT, "meq/l": _IDENT},
    "bicarbonate": {"mmol/l": _IDENT, "meq/l": _IDENT},
    "urine_output_ml": {"ml": _IDENT, "l": lambda v: v * 1000.0},
    "o2_flow": {"l/min": _IDENT},
    "heart_rate": {"/min": _IDENT, "{beats}/min": _IDENT, "bpm": _IDENT, "1/min": _IDENT},
    "resp_rate": {"/min": _IDENT, "{breaths}/min": _IDENT, "1/min": _IDENT, "bpm": _IDENT},
    "gcs": {"{score}": _IDENT, "1": _IDENT, "": _IDENT},
    "arterial_ph": {"[ph]": _IDENT, "1": _IDENT, "": _IDENT, "ph": _IDENT},
}

# IEEE 11073 unit reference ids that show up in PCD-01 OBX-6
_MDC_UNITS = {"MDC_DIM_BEAT_PER_MIN": "/min", "MDC_DIM_RESP_PER_MIN": "/min", "MDC_DIM_PERCENT": "%",
              "MDC_DIM_MMHG": "mm[Hg]", "MDC_DIM_DEGC": "Cel", "MDC_DIM_FAHR": "[degF]",
              "MDC_DIM_KILO_PASCAL": "kPa"}


def to_engine_unit(feature: str, value: float, unit: Optional[str]) -> Optional[float]:
    """Convert ``value`` in ``unit`` into the engine unit for ``feature``; None if impossible."""
    u = (unit or "").strip()
    u = _MDC_UNITS.get(u, u).lower()
    table = _CONVERSIONS.get(feature)
    if table is None:
        return value
    if u in table:
        return float(table[u](value))
    if u == "" and feature in ("heart_rate", "resp_rate", "spo2", "sbp", "dbp", "map", "temperature"):
        return value  # unitless vitals from a device: accept as engine unit (flagged by plausibility checks)
    return None
