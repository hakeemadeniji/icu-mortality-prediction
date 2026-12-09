"""
Train, evaluate and seal the ICU-MP mortality model; write its model card.

    venv/Scripts/python.exe train_model.py                     # synthetic cohort (demo artifact)
    MIMIC_COHORT_CSV=/path/mimic_cohort.csv venv/Scripts/python.exe train_model.py --version 2.0.0

    # real open data (see docs/REAL_DATA_MODEL.md): nested repeated cross-validation + external validation
    venv/Scripts/python.exe build_open_cohorts.py --eicu ... --mimic ... --out ../data/processed
    venv/Scripts/python.exe train_model.py --cohort-csv ../data/processed/eicu_landmark24.csv \
        --external-csv ../data/processed/mimic_landmark24.csv --baseline model_registry/icu-mp-mortality-synthetic.json \
        --version 2.1.0 --artifact model_registry/icu-mp-mortality.json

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
import json
import os
from pathlib import Path
from typing import Dict, List

import numpy as np

from services import alert_policy, pipeline
from services import clinical_scores as cs
from services import model_eval as me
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
    ap.add_argument("--cohort-csv", help="real-data flow: cohort CSV from build_open_cohorts.py")
    ap.add_argument("--external-csv", help="real-data flow: independent cohort CSV for external validation")
    ap.add_argument("--external-label", default="MIMIC-IV Clinical Database Demo 2.2")
    ap.add_argument("--baseline", default=str(REGISTRY / "icu-mp-mortality-synthetic.json"),
                    help="real-data flow: the synthetic-trained artifact to compare against on the same patients")
    ap.add_argument("--cohort-summary", help="real-data flow: JSON written by build_open_cohorts.py --summary")
    ap.add_argument("--view-name", default="landmark24")
    ap.add_argument("--site-validated", action="store_true",
                    help="real-data flow: attest that the training data are this deployment site's own and the model has "
                         "passed local validation (lifts the production-mode gate in main.py); leave off for open data")
    ap.add_argument("--repeats", type=int, default=10)
    ap.add_argument("--boot", type=int, default=400)
    ap.add_argument("--artifact", default=str(REGISTRY / "icu-mp-mortality.json"))
    ap.add_argument("--card", default=str(CARD))
    args = ap.parse_args()
    if args.cohort_csv:
        return main_real(args)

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


# ---------------------------------------------------------------------------
# Real open-data flow: repeated nested cross-validation + external validation + baseline comparison
# ---------------------------------------------------------------------------
DATASETS = {
    "eicu": {"name": "eICU Collaborative Research Database Demo", "version": "2.0.1",
             "url": "https://physionet.org/content/eicu-crd-demo/2.0.1/", "doi": "10.13026/4mxk-na84",
             "licence": "Open Data Commons Open Database License (ODbL) v1.0"},
    "mimic": {"name": "MIMIC-IV Clinical Database Demo", "version": "2.2",
              "url": "https://physionet.org/content/mimic-iv-demo/2.2/", "doi": "10.13026/dp1f-ex47",
              "licence": "Open Data Commons Open Database License (ODbL) v1.0"},
}
# Non-inferiority margin for "at least as good in discrimination" (paired AUROC difference, lower 95 % bound).
AUROC_MARGIN = -0.02
TIER_CUTS = (("watch", 0.15), ("urgent", 0.30), ("emergency", 0.50))   # alert_policy.PolicyConfig defaults


def _r(x, d=3):
    return None if x is None or (isinstance(x, float) and np.isnan(x)) else round(float(x), d)


def _rep(rep: Dict) -> Dict:
    return {k: {"value": _r(v["value"]), "lo": _r(v["lo"]), "hi": _r(v["hi"])} for k, v in rep.items()}


def _score_auc(snaps, y, key, fn):
    pr, idx = [], []
    for i, snap in enumerate(snaps):
        r = fn(snap)
        if r.computable:
            pr.append(float(r.score)); idx.append(i)
    idx = np.asarray(idx)
    ci = me.metric_with_ci(me.auc, np.asarray(pr)[None, :], y[idx], reps=300)
    return {"name": fn({}).name, "n": int(len(idx)), "events": int(y[idx].sum()),
            "auroc": _r(ci["value"]), "auroc_95ci": [_r(ci["lo"]), _r(ci["hi"])]}


def _tier_table(p: np.ndarray, y: np.ndarray) -> Dict:
    """Effect of the mortality-estimate thresholds in alert_policy: who lands in which tier, and what happened to them."""
    rows, prev = [], 0.0
    cuts = [("none", 0.0)] + list(TIER_CUTS)
    for i, (name, lo) in enumerate(cuts):
        hi = cuts[i + 1][1] if i + 1 < len(cuts) else 1.0001
        m = (p >= lo) & (p < hi)
        rows.append({"tier_from_mortality_estimate": name, "range": f"{lo:.2f}-{min(hi, 1):.2f}", "n": int(m.sum()),
                     "share": _r(m.mean()), "observed_mortality": _r(y[m].mean()) if m.any() else None})
    at = {}
    for name, lo in TIER_CUTS:
        flag = p >= lo
        at[name] = {"flagged_share": _r(flag.mean()), "sensitivity": _r(y[flag].sum() / max(y.sum(), 1)),
                    "ppv": _r(y[flag].mean()) if flag.any() else None}
    return {"bands": rows, "at_or_above": at}


def _policy_tiers(snaps, p, y) -> Dict:
    """What the alert policy does on these patients: the full tier (rules + mortality estimate, default thresholds)
    when the mortality estimate is ``p`` (None = rules only). Pageable = urgent or emergency."""
    cfg = alert_policy.PolicyConfig()
    tiers = []
    for i, sn in enumerate(snaps):
        ev = pipeline.evaluate(sn, policy=cfg)
        if p is not None:
            ev["model"] = {"probability": float(p[i])}
        tiers.append(alert_policy.compute_tier(ev, cfg)[0])
    t = np.asarray(tiers)
    rows = {}
    for name in alert_policy.TIERS:
        m = t == name
        rows[name] = {"n": int(m.sum()), "share": _r(m.mean()), "observed_mortality": _r(y[m].mean()) if m.any() else None}
    pg = np.isin(t, ["urgent", "emergency"])
    em = t == "emergency"
    return {"tiers": rows,
            "pageable": {"share": _r(pg.mean()), "sensitivity": _r(y[pg].sum() / max(y.sum(), 1)), "ppv": _r(y[pg].mean())},
            "emergency": {"share": _r(em.mean()), "sensitivity": _r(y[em].sum() / max(y.sum(), 1)),
                          "ppv": _r(y[em].mean()) if em.any() else None}}


def _subgroups(snaps, p, y):
    out = {}
    for dim in ("sex", "age", "ethnicity"):
        labels = [_label(sn, dim) for sn in snaps]
        rep = vm.subgroup_metrics(p.tolist(), y.astype(int).tolist(), labels)
        out[dim] = {k: {"n": v["n"], "events": v["events"], "auroc": _r(v["auroc"])} for k, v in rep.items()}
    return out


def main_real(args) -> None:
    from services import mimic_adapter
    snaps, ys = mimic_adapter.load_cohort_from_csv(args.cohort_csv)
    y = np.asarray(ys, dtype=float)
    X = np.vstack([mm.featurize(s)[0] for s in snaps])
    miss = np.vstack([[f in mm.featurize(s)[1] for f in [x.name for x in mm.FEATURES]] for s in snaps]).mean(axis=0)
    n_feat = X.shape[1]
    baseline = mm.MortalityModel.load(args.baseline)
    p_syn = np.asarray([baseline.predict(s)["probability"] for s in snaps])

    # internal estimate: repeated, stratified, nested CV (penalty chosen inside every training fold)
    oof, chosen = me.nested_oof(X, y, repeats=args.repeats, seed=args.seed)
    l2 = float(max(sorted(set(chosen)), key=chosen.count))   # the penalty chosen most often
    b0, b = mm.fit_logistic(X, y, l2=l2)           # the shipped coefficients: all patients, chosen penalty
    P_syn = np.tile(p_syn, (args.repeats, 1))
    internal, base = me.report(oof, y, reps=args.boot), me.report(P_syn, y, reps=args.boot)
    diff = {"auroc": me.paired_difference(me.auc, oof, P_syn, y, reps=args.boot),
            "brier": me.paired_difference(me.brier, oof, P_syn, y, reps=args.boot),
            "expected_calibration_error": me.paired_difference(me.expected_calibration_error, oof, P_syn, y, reps=args.boot)}
    p0 = oof[0]
    comparators = {k: _score_auc(snaps, y, k, fn) for k, fn in (("saps2", cs.score_saps2), ("apache2", cs.score_apache2),
                                                                 ("sofa", cs.score_sofa), ("news2", cs.score_news2))}

    external = None
    if args.external_csv:
        es, ey = mimic_adapter.load_cohort_from_csv(args.external_csv)
        ey = np.asarray(ey, dtype=float)
        EX = np.vstack([mm.featurize(s)[0] for s in es])
        p_new = mm._sigmoid(b0 + EX @ b)
        p_old = np.asarray([baseline.predict(s)["probability"] for s in es])
        external = {
            "n": int(len(ey)), "events": int(ey.sum()), "source": args.external_label,
            "real_model": _rep(me.report(p_new[None, :], ey, reps=args.boot)),
            "synthetic_model": _rep(me.report(p_old[None, :], ey, reps=args.boot)),
            "auroc_difference_real_minus_synthetic": {k: _r(v) for k, v in
                                                      me.paired_difference(me.auc, p_new[None, :], p_old[None, :], ey,
                                                                           reps=args.boot).items()},
            "comparators": {k: _score_auc(es, ey, k, fn) for k, fn in (("saps2", cs.score_saps2), ("apache2", cs.score_apache2))},
            "mean_predicted": {"real_model": _r(p_new.mean()), "synthetic_model": _r(p_old.mean()), "observed": _r(ey.mean())},
        }

    d = {k: {a: _r(c) for a, c in v.items()} for k, v in diff.items()}
    cal_ok = (abs(internal["calibration_slope"]["value"] - 1) < abs(base["calibration_slope"]["value"] - 1)
              and abs(internal["calibration_intercept"]["value"]) < abs(base["calibration_intercept"]["value"])
              and diff["brier"]["hi"] < 0)
    rule = {
        "discrimination_at_least_as_good": bool(diff["auroc"]["value"] >= 0 and diff["auroc"]["lo"] >= AUROC_MARGIN),
        "calibration_clearly_not_worse": bool(cal_ok),
        "auroc_noninferiority_margin": AUROC_MARGIN,
        "note": "Evaluated on the same real patients; the real-data model is scored out-of-fold, the synthetic-trained "
                "model has never seen these patients. Feature-handling parity and alert-tier analysis are separate checks.",
    }

    cohort = {"file": Path(args.cohort_csv).name, "n": int(len(y)), "events": int(y.sum()),
              "event_rate": _r(y.mean(), 4), "features": n_feat, "events_per_feature": _r(y.sum() / n_feat, 1),
              "missing_fraction_by_feature": {f.name: _r(m) for f, m in zip(mm.FEATURES, miss)},
              **(json.loads(Path(args.cohort_summary).read_text())[Path(args.cohort_csv).stem] if args.cohort_summary else {})}
    metrics = {
        "design": f"{args.repeats} x repeated stratified 5-fold cross-validation, all patients scored out-of-fold; the L2 penalty "
                  f"is chosen by inner 3-fold CV inside every training fold (nested). Intervals: percentile bootstrap over "
                  f"patients ({args.boot} resamples), so they include cohort sampling variability. The shipped coefficients are "
                  f"refit on all {len(y)} patients with L2 = {l2:g} (the penalty chosen most often).",
        "view": args.view_name,
        "l2_selected": l2, "l2_chosen_per_fold": sorted(set(chosen)),
        "cohort": cohort,
        # top-level keys kept for the Governance page / model-card API
        "auroc": _r(internal["auroc"]["value"]), "auroc_95ci": [_r(internal["auroc"]["lo"]), _r(internal["auroc"]["hi"])],
        "brier": _r(internal["brier"]["value"], 4),
        "calibration_intercept": _r(internal["calibration_intercept"]["value"]),
        "calibration_slope": _r(internal["calibration_slope"]["value"]),
        "internal": _rep(internal),
        "synthetic_baseline": {"version": baseline.version, "sha256": baseline.sha256, "same_patients": _rep(base),
                               "paired_difference_real_minus_synthetic": d},
        "calibration_table": vm.calibration_table(p0.tolist(), y.astype(int).tolist(), bins=10),
        "calibration_table_synthetic": vm.calibration_table(p_syn.tolist(), y.astype(int).tolist(), bins=10),
        "comparators_auroc": comparators,
        "subgroup_auroc": _subgroups(snaps, p0, y),
        "alert_tiers": {"real_model_out_of_fold": _tier_table(p0, y), "synthetic_model": _tier_table(p_syn, y)},
        "policy_tiers": {"rules_only": _policy_tiers(snaps, None, y), "synthetic_model": _policy_tiers(snaps, p_syn, y),
                         "real_model_out_of_fold": _policy_tiers(snaps, p0, y)},
        "external_validation": external,
        "promotion_rule": rule,
    }
    ds = [DATASETS["eicu"]] + ([DATASETS["mimic"]] if external else [])
    notes = [
        "TRAINED ON A SMALL OPEN DEMO DATASET (eICU-CRD demo, ~1,100 adult ICU stays, 2014-2015, US). Not clinically "
        "validated and not a cleared medical device. Not for clinical use.",
    ]
    artifact = mm.build_artifact(
        b0, b, version=args.version,
        training={"source": f"eICU Collaborative Research Database Demo 2.0.1 ({args.view_name} cohort)", "synthetic": False,
                  "site_validated": bool(args.site_validated), "n": int(len(y)), "events": int(y.sum()), "seed": args.seed, "view": args.view_name,
                  "datasets": ds},
        metrics=metrics, intended_use=INTENDED_USE, notes=notes)
    out = Path(args.artifact)
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
    Path(args.card).write_text(render_card(artifact), encoding="utf-8")
    print(f"internal AUROC {metrics['auroc']} {metrics['auroc_95ci']}  Brier {metrics['brier']}  slope {metrics['calibration_slope']}")
    print("rule:", rule)
    print("wrote", out, "sha256", artifact["sha256"])
    print("wrote", args.card)


def render_card(a: Dict) -> str:
    if a["metrics"].get("design"):
        return render_card_real(a)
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


def _ci(v: Dict, d: int = 3) -> str:
    return f"{v['value']:.{d}f} ({v['lo']:.{d}f} to {v['hi']:.{d}f})"


def render_card_real(a: Dict) -> str:
    m, t = a["metrics"], a["training"]
    model = mm.MortalityModel(a)
    c, i, b = m["cohort"], m["internal"], m["synthetic_baseline"]
    L: List[str] = [f"# Model card: {a['model_id']} {a['version']}", "",
                    "> Generated by `backend/train_model.py`. Do not edit by hand; retrain to update.", ""]
    for n in a.get("notes", []):
        L += [f"> **{n}**", ""]
    L += [
        "## Summary", "",
        f"- **Outcome:** {a['outcome']}",
        f"- **Method:** {a['method']}",
        f"- **Training data:** {t['source']}; n = {t['n']}, events = {t['events']} "
        f"({c['events_per_feature']} events per feature; {c['features']} features, L2 = {m['l2_selected']:g})",
        f"- **Artifact SHA-256:** `{a['sha256']}` (pin with `MODEL_SHA256`)",
        f"- **Created:** {a['created']}",
        "- **Status:** research / demonstration. Trained on a small open demo dataset. Not validated at any "
        "clinical site, not prospectively validated, not a cleared or approved medical device.", "",
        "## Data sources", "",
    ]
    for d in t["datasets"]:
        L.append(f"- {d['name']} (version {d['version']}), {d['url']}, DOI {d['doi']}. Licence: {d['licence']}.")
    L += ["", "Cohort definition and exclusions:", "", "| Step | Stays |", "|---|---:|"]
    L += [f"| {k.replace('_', ' ')} | {v} |" for k, v in c.get("cohort", {}).items()]
    L += ["", "## Intended use", ""] + [f"- **{k.replace('_', ' ').capitalize()}:** {v}" for k, v in a["intended_use"].items()]
    L += ["", "## How performance was estimated", "", m["design"], "",
          f"## Internal performance (n = {c['n']}, events = {c['events']})", "",
          "| Metric | Real-data model, out-of-fold (95 % CI) | Synthetic-trained model v" + b["version"] + ", same patients (95 % CI) |",
          "|---|---:|---:|"]
    for k, lab in (("auroc", "AUROC"), ("brier", "Brier score"), ("calibration_intercept", "Calibration intercept (ideal 0)"),
                   ("calibration_slope", "Calibration slope (ideal 1)")):
        L.append(f"| {lab} | {_ci(i[k])} | {_ci(b['same_patients'][k])} |")
    dd = b["paired_difference_real_minus_synthetic"]
    L += ["", "Paired difference, real-data minus synthetic-trained, on the same patients (bootstrap 95 % CI): "
          f"AUROC {dd['auroc']['value']:+.3f} ({dd['auroc']['lo']:+.3f} to {dd['auroc']['hi']:+.3f}); "
          f"Brier {dd['brier']['value']:+.4f} ({dd['brier']['lo']:+.4f} to {dd['brier']['hi']:+.4f}); "
          f"calibration error {dd['expected_calibration_error']['value']:+.3f} "
          f"({dd['expected_calibration_error']['lo']:+.3f} to {dd['expected_calibration_error']['hi']:+.3f}).", "",
          "Published scores on the patients for which they are computable (the extract has no urine output or "
          "chronic-health items, so n is smaller):", "",
          "| Score | n | events | AUROC (95 % CI) |", "|---|---:|---:|---:|"]
    L += [f"| {v['name']} | {v['n']} | {v['events']} | {v['auroc']} ({v['auroc_95ci'][0]} to {v['auroc_95ci'][1]}) |"
          for v in m["comparators_auroc"].values()]
    L += ["", "### Calibration (out-of-fold, first repeat)", "",
          "| Predicted bin | n | mean predicted | observed rate |", "|---|---:|---:|---:|"]
    L += [f"| {r['bin']} | {r['n']} | {r['mean_predicted']} | {r['observed_rate']} |" for r in m["calibration_table"] if r["n"]]
    L += ["", f"### Calibration of the synthetic-trained model v{b['version']} on the same patients", "",
          "| Predicted bin | n | mean predicted | observed rate |", "|---|---:|---:|---:|"]
    L += [f"| {r['bin']} | {r['n']} | {r['mean_predicted']} | {r['observed_rate']} |"
          for r in m["calibration_table_synthetic"] if r["n"]]
    L += ["", "### Subgroups (out-of-fold AUROC)", ""]
    for dim, groups in m["subgroup_auroc"].items():
        L += [f"**By {dim}:** " + " · ".join(f"{g} {v['auroc']} (n={v['n']}, events={v['events']})" for g, v in groups.items()), ""]
    ptiers = m.get("policy_tiers")
    ext = m.get("external_validation")
    if ext:
        L += [f"## External validation: {ext['source']} (n = {ext['n']}, events = {ext['events']})", "",
              "A different hospital and era, not used in training. With this few events the intervals are very wide; "
              "treat as a sanity check, not as evidence of performance.", "",
              "| Metric | Real-data model (95 % CI) | Synthetic-trained model (95 % CI) |", "|---|---:|---:|"]
        for k, lab in (("auroc", "AUROC"), ("brier", "Brier score"), ("calibration_slope", "Calibration slope"),
                       ("calibration_intercept", "Calibration intercept")):
            L.append(f"| {lab} | {_ci(ext['real_model'][k])} | {_ci(ext['synthetic_model'][k])} |")
        mp = ext["mean_predicted"]
        L += ["", f"Mean predicted mortality: real-data model {mp['real_model']}, synthetic-trained model "
              f"{mp['synthetic_model']}; observed {mp['observed']}.", ""]
        L += [f"{v['name']}: AUROC {v['auroc']} ({v['auroc_95ci'][0]} to {v['auroc_95ci'][1]}), n = {v['n']}."
              for v in ext["comparators"].values()]
        L.append("")
    r = m["promotion_rule"]
    L += ["## Promotion rule", "",
          "Promote only if, on real held-out data, discrimination is at least as good as the synthetic-trained model "
          f"(paired AUROC difference >= 0 and its lower 95 % bound >= {r['auroc_noninferiority_margin']}) and calibration is "
          "clearly not worse (slope closer to 1, intercept closer to 0, lower Brier with the upper bound of the paired "
          "difference below 0), and the feature handling at inference matches training. The 0.02 margin is a judgement by the "
          "author of this change, not a regulatory value. Measured here: "
          f"discrimination criterion {'met' if r['discrimination_at_least_as_good'] else 'NOT met'}; "
          f"calibration criterion {'met' if r['calibration_clearly_not_worse'] else 'NOT met'}. "
          "Feature-handling parity is enforced by `tests/test_open_cohorts.py`.", "",
          "## Effect on alert tiers", "",
          "The alert policy raises a tier from the mortality estimate at 0.15 (watch), 0.30 (urgent) and 0.50 (emergency). "
          "Share of the cohort at or above each cut, and what happened to them:", "",
          "| Model | Cut | Share flagged | Sensitivity | Observed mortality among flagged |", "|---|---:|---:|---:|---:|"]
    for lab, key in (("real-data (out-of-fold)", "real_model_out_of_fold"), (f"synthetic-trained v{b['version']}", "synthetic_model")):
        for name, v in m["alert_tiers"][key]["at_or_above"].items():
            cut = dict(TIER_CUTS)[name]
            L.append(f"| {lab} | {cut:.2f} ({name}) | {v['flagged_share']} | {v['sensitivity']} | {v['ppv']} |")
    if ptiers:
        L += ["", "Complete policy on the same patients (all rules plus the mortality estimate; pageable = urgent or emergency):", "",
              "| Mortality estimate from | none | watch | urgent | emergency | pageable share | pageable sensitivity | pageable PPV | emergency share | emergency sensitivity |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for lab, key in (("rules only (no model)", "rules_only"), (f"synthetic-trained v{b['version']}", "synthetic_model"),
                         ("real-data (out-of-fold)", "real_model_out_of_fold")):
            v = ptiers[key]
            L.append(f"| {lab} | " + " | ".join(str(v["tiers"][x]["share"]) for x in alert_policy.TIERS)
                     + f" | {v['pageable']['share']} | {v['pageable']['sensitivity']} | {v['pageable']['ppv']} | "
                     f"{v['emergency']['share']} | {v['emergency']['sensitivity']} |")
    L += ["", "## Missing data", "",
          "A missing input contributes 0 (treated as normal) at training and at inference, identically, and is listed with "
          "every prediction. Missingness in the training cohort is large for some inputs and is informative (an arterial gas "
          "is drawn on sicker patients), so the model partly learns *whether* a test was ordered:", "",
          "| Feature | Missing in training cohort |", "|---|---:|"]
    L += [f"| {k} | {v:.0%} |" for k, v in c["missing_fraction_by_feature"].items()]
    L += ["", "## Features and weights", "",
          "Features are on the scales in the Transform column; coefficients are log-odds per unit.", "",
          "| Feature | Transform | Coefficient (log-odds per unit) |", "|---|---|---:|",
          f"| Intercept | n/a | {a['intercept']} |"]
    L += [f"| {f['label']} | {f['transform']} | {f['coef']} |" for f in model.card()["features"]]
    L += ["", "## Limitations", "",
          "- Small, old, US-only, multi-centre demo subset chosen by its publishers; not a random sample of ICU stays. "
          "Intervals above are wide and the point estimates are imprecise.",
          "- Trained and evaluated at one time point per patient (24 h after ICU admission, patients still in the ICU, with at "
          "least 3 of 5 core vital signs current). The service can score at any time; outside that setting the model is "
          "extrapolating.",
          "- Outcome is in-hospital death; no prospective, silent-mode or site validation has been done.",
          "- Not for clinical use. Local validation, calibration review and governance sign-off are required before any "
          "deployment (docs/REGULATORY.md).", "",
          "## Change control", "",
          "Any change produces a new sealed artifact with a new SHA-256. Local logistic recalibration "
          "(`mortality_model.recalibrate`) is the change pre-authorised by the predetermined change control "
          "plan; any change to features or training data requires the full validation and governance review.", ""]
    return "\n".join(L)


if __name__ == "__main__":
    main()
