"""
Build cohort CSVs from the open PhysioNet demo datasets (see docs/REAL_DATA_MODEL.md for sources and checksums).

    cd backend
    venv/Scripts/python.exe build_open_cohorts.py --eicu  ../data/raw/eicu-crd-demo-2.0.1/files \\
                                                  --mimic ../data/raw/mimic-iv-demo-2.2/files \\
                                                  --out   ../data/processed

Writes one CSV per dataset and view (``eicu_landmark24.csv`` ...) in the column contract of
``services.mimic_adapter`` and prints cohort sizes, exclusions and per-column missingness (aggregates only).
The CSVs are patient-level: they stay under data/processed/ (git-ignored) and are never committed.
Requires pandas (training/extraction only).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from services import open_cohorts as oc


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eicu", help="directory with the eICU demo *.csv.gz files")
    ap.add_argument("--mimic", help="directory with the MIMIC-IV demo hosp/ and icu/ folders")
    ap.add_argument("--out", required=True)
    ap.add_argument("--summary", help="write the aggregate summary JSON here")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    summary = {}
    for name, directory, loader, builder in (
            ("eicu", args.eicu, oc.load_eicu_tables, oc.build_eicu),
            ("mimic", args.mimic, oc.load_mimic_tables, oc.build_mimic)):
        if not directory:
            continue
        tables = loader(directory)
        for view in ("worst24", "landmark24"):
            df, ex = builder(tables, view)
            df.to_csv(out / f"{name}_{view}.csv", index=False)
            summary[f"{name}_{view}"] = {"cohort": ex, "missing_fraction": oc.missingness(df)}
            print(f"{name} {view}: n={len(df)} deaths={int(df['mortality'].sum())}")
    text = json.dumps(summary, indent=2)
    if args.summary:
        Path(args.summary).write_text(text, encoding="utf-8")
    else:
        print(text)


if __name__ == "__main__":
    main()
