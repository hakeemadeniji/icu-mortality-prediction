"""frontend/src/lib/smart.ts adaptScopes(), run with Node (>= 22.18 strips TypeScript types). Skipped without Node."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SMART_TS = Path(__file__).resolve().parents[2] / "frontend" / "src" / "lib" / "smart.ts"
NODE = shutil.which("node")

REQUESTED = ("launch openid fhirUser patient/Patient.rs patient/Encounter.rs patient/Observation.rs "
             "patient/Condition.rs patient/MedicationAdministration.rs")
# scopes_supported as published by the Oracle Health open-sandbox provider persona (2026-12-09), trimmed
ORACLE_PROVIDER = ["fhirUser", "launch", "openid", "patient/Condition.crus", "patient/Condition.read",
                   "patient/Encounter.crus", "patient/Encounter.read", "patient/MedicationAdministration.read",
                   "patient/MedicationAdministration.rs", "patient/Observation.crus", "patient/Observation.read",
                   "patient/Patient.crus", "patient/Patient.read"]
EPIC = ["epic.scanning.dmsusername", "fhirUser", "launch", "openid", "profile"]


def run(requested, supported):
    code = ("import { adaptScopes } from %s\nconst a = JSON.parse(process.argv[1])\n"
            "console.log(JSON.stringify(adaptScopes(a[0], a[1])))" % json.dumps(SMART_TS.as_uri()))
    out = subprocess.run([NODE, "--input-type=module", "-e", code, json.dumps([requested, supported])],
                         capture_output=True, text=True, timeout=60, check=True).stdout
    return json.loads(out)


pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")


def test_oracle_provider_gets_v1_equivalents_where_v2_is_not_listed():
    r = run(REQUESTED, ORACLE_PROVIDER)
    assert r["scope"].split() == ["launch", "openid", "fhirUser", "patient/Patient.read", "patient/Encounter.read",
                                  "patient/Observation.read", "patient/Condition.read",
                                  "patient/MedicationAdministration.rs"]
    assert len(r["changes"]) == 4
    assert not any(".crus" in s for s in r["scope"].split())     # never widened to a write-capable scope


def test_epic_lists_no_resource_scopes_so_the_request_is_unchanged():
    assert run(REQUESTED, EPIC) == {"scope": REQUESTED, "changes": []}


def test_missing_or_unrelated_discovery_data_leaves_the_request_alone():
    assert run(REQUESTED, None)["scope"] == REQUESTED
    only_crus = ["patient/Observation.crus", "launch"]
    assert run("patient/Observation.rs", only_crus)["scope"] == "patient/Observation.rs"
