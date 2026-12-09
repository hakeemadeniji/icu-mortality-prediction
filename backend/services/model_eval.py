"""
Resampling-based evaluation for small real cohorts (numpy only).

With a few hundred events a single train/test split gives intervals too wide to compare models, so the
real-data flow uses repeated, stratified, nested cross-validation: every patient is scored by models that
never saw them, the L2 strength is chosen *inside* each training fold, and all intervals are percentile
bootstrap intervals over patients (so they include the sampling variability of the cohort itself).
"""

from __future__ import annotations

from typing import Callable, Dict, List, Sequence, Tuple

import numpy as np

from services import mortality_model as mm

L2_GRID = (0.3, 1.0, 3.0, 10.0, 30.0, 100.0)


def auc(p: np.ndarray, y: np.ndarray) -> float:
    """Tie-corrected AUROC (Mann-Whitney); nan if only one class."""
    y = np.asarray(y)
    n1 = int(y.sum())
    n0 = len(y) - n1
    if n1 == 0 or n0 == 0:
        return float("nan")
    _, inv, counts = np.unique(p, return_inverse=True, return_counts=True)
    avg_rank = np.cumsum(counts) - (counts - 1) / 2.0     # mean 1-based rank of each tie block
    ranks = avg_rank[inv]
    return float((ranks[y == 1].sum() - n1 * (n1 + 1) / 2.0) / (n1 * n0))


def logloss(p: np.ndarray, y: np.ndarray) -> float:
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def brier(p: np.ndarray, y: np.ndarray) -> float:
    return float(np.mean((p - y) ** 2))


def cal(p: np.ndarray, y: np.ndarray) -> Tuple[float, float]:
    """(intercept, slope) of logistic recalibration; ideal (0, 1)."""
    return mm.calibration_slope_intercept(p, y.astype(float))


def stratified_folds(y: np.ndarray, k: int, rng: np.random.Generator) -> np.ndarray:
    fold = np.zeros(len(y), dtype=int)
    for cls in (0, 1):
        idx = np.flatnonzero(y == cls)
        idx = idx[rng.permutation(len(idx))]
        fold[idx] = np.arange(len(idx)) % k
    return fold


def choose_l2(X: np.ndarray, y: np.ndarray, rng: np.random.Generator, grid=L2_GRID, k: int = 3) -> float:
    """Inner cross-validation: the penalty with the lowest log-loss."""
    fold = stratified_folds(y, k, rng)
    best, best_l2 = None, grid[0]
    for l2 in grid:
        oof = np.zeros(len(y))
        for f in range(k):
            tr, te = fold != f, fold == f
            b0, b = mm.fit_logistic(X[tr], y[tr], l2=l2)
            oof[te] = mm._sigmoid(b0 + X[te] @ b)
        ll = logloss(oof, y)
        if best is None or ll < best:
            best, best_l2 = ll, l2
    return best_l2


def nested_oof(X: np.ndarray, y: np.ndarray, *, repeats: int = 10, folds: int = 5, seed: int = 2026,
               grid=L2_GRID) -> Tuple[np.ndarray, List[float]]:
    """Out-of-fold probabilities, shape (repeats, n), and the penalties chosen in every outer fold."""
    rng = np.random.default_rng(seed)
    out = np.zeros((repeats, len(y)))
    chosen: List[float] = []
    for r in range(repeats):
        fold = stratified_folds(y, folds, rng)
        for f in range(folds):
            tr, te = fold != f, fold == f
            l2 = choose_l2(X[tr], y[tr], rng, grid)
            chosen.append(l2)
            b0, b = mm.fit_logistic(X[tr], y[tr], l2=l2)
            out[r, te] = mm._sigmoid(b0 + X[te] @ b)
    return out, chosen


def _mean_metric(fn: Callable[[np.ndarray, np.ndarray], float], P: np.ndarray, y: np.ndarray) -> float:
    return float(np.nanmean([fn(p, y) for p in np.atleast_2d(P)]))


def metric_with_ci(fn, P: np.ndarray, y: np.ndarray, *, reps: int = 400, seed: int = 7) -> Dict[str, float]:
    """Mean over the rows of ``P`` (repeats) with a percentile bootstrap-over-patients 95 % interval."""
    P = np.atleast_2d(P)
    rng = np.random.default_rng(seed)
    vals = []
    for _ in range(reps):
        i = rng.integers(0, len(y), len(y))
        if y[i].min() == y[i].max():
            continue
        vals.append(_mean_metric(fn, P[:, i], y[i]))
    return {"value": _mean_metric(fn, P, y), "lo": float(np.percentile(vals, 2.5)),
            "hi": float(np.percentile(vals, 97.5))}


def paired_difference(fn, P_a: np.ndarray, P_b: np.ndarray, y: np.ndarray, *, reps: int = 400,
                      seed: int = 11) -> Dict[str, float]:
    """metric(A) - metric(B) on the same patients, bootstrap over patients (paired)."""
    P_a, P_b = np.atleast_2d(P_a), np.atleast_2d(P_b)
    rng = np.random.default_rng(seed)
    vals = []
    for _ in range(reps):
        i = rng.integers(0, len(y), len(y))
        if y[i].min() == y[i].max():
            continue
        vals.append(_mean_metric(fn, P_a[:, i], y[i]) - _mean_metric(fn, P_b[:, i], y[i]))
    return {"value": _mean_metric(fn, P_a, y) - _mean_metric(fn, P_b, y),
            "lo": float(np.percentile(vals, 2.5)), "hi": float(np.percentile(vals, 97.5))}


def report(P: np.ndarray, y: np.ndarray, *, reps: int = 400) -> Dict[str, Dict[str, float]]:
    """AUROC, Brier, calibration intercept and slope, each with a 95 % bootstrap interval."""
    return {
        "auroc": metric_with_ci(auc, P, y, reps=reps),
        "brier": metric_with_ci(brier, P, y, reps=reps),
        "calibration_intercept": metric_with_ci(lambda p, yy: cal(p, yy)[0], P, y, reps=reps),
        "calibration_slope": metric_with_ci(lambda p, yy: cal(p, yy)[1], P, y, reps=reps),
    }


def expected_calibration_error(p: np.ndarray, y: np.ndarray, bins: int = 10) -> float:
    """Mean |observed - predicted| across equal-count bins, weighted by bin size."""
    order = np.argsort(p)
    chunks = np.array_split(order, bins)
    return float(sum(len(c) * abs(y[c].mean() - p[c].mean()) for c in chunks if len(c)) / len(y))
