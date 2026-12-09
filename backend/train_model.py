"""
Train, evaluate and seal the ICU-MP mortality model; write its model card.

    venv/Scripts/python.exe train_model.py                     # synthetic cohort (demo artifact)
    MIMIC_COHORT_CSV=/path/mimic_cohort.csv venv/Scripts/python.exe train_model.py --version 2.0.0

Split 60/20/20 (train / validation for the L2 strength / held-out test). Reports on the
TEST split only: AUROC with a bootstrap 95 % CI, Brier score, calibration slope and
intercept, a calibration table, AUROC by sex / age group / ethnicity, and the published
SAPS II and APACHE II scores on the same patients as comparators.

Outputs:
  model_registry/icu-mp-mortality.json   sealed artifact (SHA-256 printed; pin it in MODEL_SHA256)
  ../docs/MODEL_CARD.md                  human-readable model card
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Dict, List

import numpy as np

from services import clinical_scores as cs
from services import mortality_model as mm
from services import synthetic_cohort
from services import validation_metrics as vm
from validate_scores import _label  # same subgroup definitions as the score validation

BACKEND = Path(__file__).resolve().parent
REGISTRY = BACKEND / "model_registry"
CARD = BACKEND.parent / "docs" / "MODEL_CARD.md"

INTENDED_USE = {
    "intended_use": "Estimate in-hospital mortality risk for adult ICU patients from routinely charted "
                    "vitals, labs and organ support, to help clinicians recognise patients who need review.",
    "intended_users": "ICU nurses, intensivists, rapid-response teams.",
    "population": "Adults (18+) in intensive care.",
    "not_for": "Children; patients outside ICU; triage of admission or withdrawal-of-care decisions; "
               "use as the sole basis for any treatment decision.",
}


def load(n: int, seed: int):
    path = os.environ.get("MIMIC_COHORT_CSV")
    if path:
        from services import mimic_adapter
        snaps, ys = mimic_adapter.load_cohort_from_csv(path)
        return snaps, ys, {"source": f"MIMIC-IV first-day cohort ({Path(path).name})", "synthetic": False}
    snaps, ys = synthetic_cohort.generate_cohort(n=n, seed=seed)
    return snaps, ys, {"source": f"synthetic cohort (services/synthetic_cohort.py, n={n}, seed={seed})",
                       "synthetic": True}


def bootstrap_auc(p, y, reps=500, seed=7):
    rng = np.random.default_rng(seed)
    p, y = np.asarray(p), np.asarray(y)
    vals = []
    for _ in range(reps):
        i = rng.integers(0, len(y), len(y))
        a = vm.auroc(p[i].tolist(), y[i].tolist())
        if a is not None:
            vals.append(a)
    return [round(float(np.percentile(vals, 2.5)), 3), round(float(np.percentile(vals, 97.5)), 3)]


def logloss(p, y):
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=6000)
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--version", default="2.0.0-demo")
    args = ap.parse_args()

    snaps, ys, src = load(args.n, args.seed)
    X = np.vstack([mm.featurize(s)[0] for s in snaps])
    y = np.asarray(ys, dtype=float)
    rng = np.random.default_rng(args.seed)
    idx = rng.permutation(len(y))
    n_tr, n_va = int(0.6 * len(y)), int(0.2 * len(y))
    tr, va, te = idx[:n_tr], idx[n_tr:n_tr + n_va], idx[n_tr + n_va:]

    best = None
    for l2 in (0.1, 1.0, 3.0, 10.0, 30.0):
        b0, b = mm.fit_logistic(X[tr], y[tr], l2=l2)
        ll = logloss(mm._sigmoid(b0 + X[va] @ b), y[va])
        if best is None or ll < best[0]:
            best = (ll, l2)
    l2 = best[1]
    # Refit on train + validation with the chosen penalty; test stays untouched.
    trva = np.concatenate([tr, va])
    b0, b = mm.fit_logistic(X[trva], y[trva], l2=l2)

    p_te = mm._sigmoid(b0 + X[te] @ b)
    y_te = y[te].astype(int)
    test_snaps = [snaps[i] for i in te]
    a, s = mm.calibration_slope_intercept(p_te, y_te.astype(float))

    comparators = {}
    for key, fn in (("saps2", cs.score_saps2), ("apache2", cs.score_apache2), ("sofa", cs.score_sofa),
                    ("news2", cs.score_news2)):
        pr, yy = [], []
        for snap, yv in zip(test_snaps, y_te):
            r = fn(snap)
            if r.computable:
                pr.append(float(r.score)); yy.append(int(yv))
        comparators[key] = {"name": fn({}).name, "auroc": round(vm.auroc(pr, yy), 3), "n": len(pr)}

    subgroups = {}
    for dim in ("sex", "age", "ethnicity"):
        labels = [_label(sn, dim) for sn in test_snaps]
        rep = vm.subgroup_metrics(p_te.tolist(), y_te.tolist(), labels)
        subgroups[dim] = {k: {"n": v["n"], "auroc": None if v["auroc"] is None else round(v["auroc"], 3)} for k, v in rep.items()}

    metrics = {
        "split": {"train": int(n_tr), "validation": int(n_va), "test": int(len(te))},
        "events_test": int(y_te.sum()),
        "l2_selected": l2,
        "auroc": round(vm.auroc(p_te.tolist(), y_te.tolist()), 3),
        "auroc_95ci": bootstrap_auc(p_te, y_te),
        "brier": round(vm.brier_score(p_te.tolist(), y_te.tolist()), 4),
        "calibration_intercept": round(a, 3),
        "calibration_slope": round(s, 3),
        "calibration_table": vm.calibration_table(p_te.tolist(), y_te.tolist(), bins=10),
        "comparators_test_auroc": comparators,
        "subgroup_auroc": subgroups,
    }
    notes = []
    if src["synthetic"]:
        notes.append("DEMONSTRATION ARTIFACT trained on a synthetic cohort. It shows the pipeline working "
                     "end to end and has no clinical validity. Retrain on real ICU data (MIMIC-IV, eICU or "
                     "local data) and validate externally before any clinical use.")
    artifact = mm.build_artifact(
        b0, b, version=args.version,
        training={**src, "n": int(len(y)), "events": int(y.sum()), "seed": args.seed},
        metrics=metrics, intended_use=INTENDED_USE, notes=notes)

    REGISTRY.mkdir(exist_ok=True)
    out = REGISTRY / "icu-mp-mortality.json"
    import json
    out.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
    CARD.write_text(render_card(artifact), encoding="utf-8")
    print(f"AUROC {metrics['auroc']} {metrics['auroc_95ci']}  Brier {metrics['brier']}  "
          f"cal. slope {metrics['calibration_slope']}  intercept {metrics['calibration_intercept']}")
    print("wrote", out, "sha256", artifact["sha256"])
    print("wrote", CARD)


def render_card(a: Dict) -> str:
    m, t = a["metrics"], a["training"]
    model = mm.MortalityModel(a)
    lines: List[str] = [
        f"# Model card — {a['model_id']} {a['version']}",
        "",
        "> Generated by `backend/train_model.py`. Do not edit by hand; retrain to update.",
        "",
    ]
    for n in a.get("notes", []):
        lines += [f"> **{n}**", ""]
    lines += [
        "## Summary",
        "",
        f"- **Outcome:** {a['outcome']}",
        f"- **Method:** {a['method']}",
        f"- **Training data:** {t['source']} · n = {t['n']} · events = {t['events']}",
        f"- **Artifact SHA-256:** `{a['sha256']}` (pin with `MODEL_SHA256`)",
        f"- **Created:** {a['created']}",
        "",
        "## Intended use",
        "",
    ] + [f"- **{k.replace('_', ' ').capitalize()}:** {v}" for k, v in a["intended_use"].items()] + [
        "",
        "## Performance on the held-out test split",
        "",
        f"Test n = {m['split']['test']}, events = {m['events_test']}.",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| AUROC (95 % bootstrap CI) | {m['auroc']} ({m['auroc_95ci'][0]}–{m['auroc_95ci'][1]}) |",
        f"| Brier score | {m['brier']} |",
        f"| Calibration intercept (ideal 0) | {m['calibration_intercept']} |",
        f"| Calibration slope (ideal 1) | {m['calibration_slope']} |",
        "",
        "Published scores on the same test patients:",
        "",
        "| Score | n | AUROC |",
        "|---|---:|---:|",
    ] + [f"| {c['name']} | {c['n']} | {c['auroc']} |" for c in m["comparators_test_auroc"].values()] + [
        "",
        "### Calibration (test split)",
        "",
        "| Predicted bin | n | mean predicted | observed rate |",
        "|---|---:|---:|---:|",
    ] + [f"| {r['bin']} | {r['n']} | {r['mean_predicted']} | {r['observed_rate']} |"
         for r in m["calibration_table"] if r["n"]] + [
        "",
        "### Subgroups (test split AUROC)",
        "",
    ]
    for dim, groups in m["subgroup_auroc"].items():
        lines += [f"**By {dim}:** " + " · ".join(f"{g} {v['auroc']} (n={v['n']})" for g, v in groups.items()), ""]
    lines += [
        "## Features and weights",
        "",
        "Missing values contribute 0 (treated as normal) and are listed with every prediction.",
        "",
        "| Feature | Transform | Coefficient (log-odds per unit) |",
        "|---|---|---:|",
        f"| Intercept | — | {a['intercept']} |",
    ] + [f"| {f['label']} | {f['transform']} | {f['coef']} |" for f in model.card()["features"]] + [
        "",
        "## Change control",
        "",
        "Any change produces a new sealed artifact with a new SHA-256. Local logistic recalibration "
        "(`mortality_model.recalibrate`) is the change pre-authorised by the predetermined change control "
        "plan; any change to features or training data requires the full validation and governance review.",
        "",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    main()
