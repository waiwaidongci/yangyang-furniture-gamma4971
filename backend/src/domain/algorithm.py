"""Estimate strictly positive cleaning fluid usage under changing variance.

History rows with ``observed=1`` carry either an exact measurement
(``censored=0``) or a lower bound (``censored=1``).  A lower bound is recorded
when a trial wash used its whole cup and the chair was still not clean: the
true consumption is known only to be *at least* ``used_ml``.  Those rows are
right-censored and enter the Gamma likelihood through their survival
probability instead of being discarded.

Portions are calibrated per fabric.  For each fabric the smallest candidate
multiplier whose holdout portions already cover at least ``coverage_target``
of the exactly measured holdout chairs is chosen, then the estimate is
multiplied and rounded up to whole 25 mL cups.  A fabric that cannot reach the
coverage target within the candidate multipliers is flagged for trial use.
"""

import math

import numpy as np
from scipy.optimize import minimize
from scipy.special import gammaincc, gammaln
from sklearn.linear_model import GammaRegressor
from sklearn.metrics import mean_gamma_deviance
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import StandardScaler

from src.domain.numeric import matrix, number


INPUTS = ("area_m2", "absorbency_pct", "soil_grade", "retest_needed")
SEED = 622
CUP_ML = 25
DEFAULT_MULTIPLIERS = tuple(round(1.0 + 0.05 * index, 2) for index in range(21))


def design(rows):
    values = matrix(rows, INPUTS)
    values[:, 0] = np.log1p(values[:, 0])
    return values


def portion_ml(estimate_ml, multiplier):
    """Whole 25 mL cups, never less than one cup."""
    cups = int(np.ceil(max(0.0, float(estimate_ml)) * float(multiplier) / CUP_ML))
    return max(CUP_ML, cups * CUP_ML)


def _censored(rows):
    return np.asarray([bool(row.get("censored", 0)) for row in rows], dtype=bool)


def _exact(rows):
    return [row for row in rows if not row.get("censored", 0)]


def _fit_exact(values, target):
    scale = StandardScaler().fit(values)
    model = GammaRegressor(alpha=0.03, max_iter=500)
    model.fit(scale.transform(values), target)

    def estimate(rows):
        return model.predict(scale.transform(design(rows)))
    return estimate


def _fit_censored(values, target, censored, alpha=0.03):
    """Joint maximum likelihood for a log-link Gamma mean and shape."""
    scale = StandardScaler().fit(values)
    scaled = scale.transform(values)
    exact = ~censored
    if not exact.any():
        raise ValueError("At least one exactly measured history row is needed to anchor the censored fit.")
    rows = np.column_stack([np.ones(len(scaled)), scaled])

    # Start from the uncensored fit, treating lower bounds as if exact.
    initial = GammaRegressor(alpha=alpha, max_iter=500)
    initial.fit(scaled, target)
    beta0 = np.concatenate([[initial.intercept_], initial.coef_])
    mean0 = np.exp(np.clip(rows @ beta0, -20.0, 20.0))
    relative = (target[exact] - mean0[exact]) / mean0[exact]
    shape0 = max(0.1, float(exact.sum()) / max(1e-9, float(np.sum(relative ** 2))))

    def negative_log_likelihood(theta):
        beta = theta[:-1]
        shape = math.exp(float(theta[-1]))
        mean = np.exp(np.clip(rows @ beta, -20.0, 20.0))
        exact_mean = mean[exact]
        exact_target = target[exact]
        loglike = float(np.sum(
            (shape - 1.0) * np.log(exact_target)
            - shape * exact_target / exact_mean
            - shape * np.log(exact_mean)
            + shape * math.log(shape)
            - gammaln(shape)
        ))
        if censored.any():
            survival = gammaincc(shape, shape * target[censored] / mean[censored])
            if not np.all(np.isfinite(survival)) or np.any(survival <= 0.0):
                return 1e12
            loglike += float(np.sum(np.log(survival)))
        loglike -= 0.5 * alpha * float(np.sum(beta[1:] ** 2))
        if not np.isfinite(loglike):
            return 1e12
        return -loglike

    start = np.concatenate([beta0, [math.log(shape0)]])
    solved = minimize(
        negative_log_likelihood, start, method="L-BFGS-B",
        options={"maxiter": 4000, "ftol": 1e-12},
    )
    beta = solved.x[:-1]

    def estimate(rows_):
        design_rows = np.column_stack([np.ones(len(rows_)), scale.transform(design(rows_))])
        return np.exp(np.clip(design_rows @ beta, -20.0, 20.0))
    return estimate


def _model(history):
    values = design(history)
    target = np.asarray([row["used_ml"] for row in history], dtype=float)
    censored = _censored(history)
    if censored.any():
        return _fit_censored(values, target, censored)
    return _fit_exact(values, target)


def predict(history, candidates):
    rows = list(candidates)
    if not rows:
        return np.asarray([], dtype=float)
    return _model(list(history))(rows)


def split_holdout(history, late_ids=()):
    """Deterministic holdout split.

    ``late_ids`` are measured records that arrived after the original
    calibration.  They are moved into the holdout so the next calibration
    measures the old tier against data the original split did not see.
    """
    late_ids = set(late_ids)
    late = [row for row in history if row["id"] in late_ids]
    regular = [row for row in history if row["id"] not in late_ids]
    if len(regular) < 8:
        return list(regular), late
    train, holdout = train_test_split(regular, test_size=.25, random_state=SEED)
    return list(train), list(holdout) + late


def _coverage(measured, estimates, multiplier):
    if len(measured) == 0:
        return 0.0
    covered = sum(
        portion_ml(estimate, multiplier) >= value
        for estimate, value in zip(estimates, measured)
    )
    return float(covered) / float(len(measured))


def select_tier(estimates, measured, multipliers, target):
    """Smallest candidate multiplier reaching the coverage target.

    Returns ``(multiplier, coverage, qualified)`` where ``qualified`` is false
    when even the largest candidate stays below the target.
    """
    ordered = sorted({float(value) for value in multipliers})
    if not ordered:
        raise ValueError("At least one candidate portion multiplier is required.")
    coverage = 0.0
    for multiplier in ordered:
        coverage = _coverage(measured, estimates, multiplier)
        if coverage >= target:
            return multiplier, coverage, True
    return ordered[-1], coverage, False


def evaluate(rows, params, late_ids=()):
    ordered = sorted(rows, key=lambda row: row["id"])
    history = [row for row in ordered if row["observed"]]
    pending = [row for row in ordered if not row["observed"]]
    if len(history) < 30 or any(row["used_ml"] <= 0 for row in history):
        raise ValueError("Gamma regression requires at least 30 records with strictly positive measured volume.")
    if any(row["used_ml"] != 0 for row in pending):
        raise ValueError("Pending upholstery items must use zero for used_ml.")
    if any(row.get("censored", 0) for row in pending):
        raise ValueError("Only measured history rows can be reported as a lower bound.")
    exact_history = _exact(history)
    if len(exact_history) < 5:
        raise ValueError("Gamma regression requires at least five exactly measured history rows.")

    train, test = split_holdout(history, late_ids)
    train_exact = _exact(train)
    if len(train_exact) < 5:
        raise ValueError("Training split has too few exactly measured records; add more measured history.")
    model = _model(train)
    holdout_exact = _exact(test)
    if not holdout_exact:
        raise ValueError("Holdout split contains no exactly measured record; add more measured history.")
    measured = np.asarray([row["used_ml"] for row in holdout_exact], dtype=float)
    exact_estimates = model(holdout_exact)

    multipliers = list(params.portion_multipliers)
    target = float(params.coverage_target)
    legacy_multiplier = None
    if params.reserve_quantile is not None:
        # Deprecated single-multiplier mode for older clients.
        legacy_multiplier = max(1.0, float(np.quantile(measured / exact_estimates, params.reserve_quantile)))
        global_multiplier, global_coverage, global_qualified = legacy_multiplier, None, True
    else:
        global_multiplier, global_coverage, global_qualified = select_tier(
            exact_estimates, measured, multipliers, target,
        )

    candidates = pending or test
    estimates = model(pending) if pending else model(test)
    support = design(history if pending else train)
    ranges = support.min(axis=0), support.max(axis=0)
    fabric_columns = design(candidates)

    fabrics = sorted({row["fabric"] for row in candidates})
    tiers = {}
    for fabric in fabrics:
        if legacy_multiplier is not None:
            tiers[fabric] = {
                "multiplier": number(legacy_multiplier), "coverage": 1.0,
                "coverage_target": target, "holdout_items": 0,
                "qualified": True, "basis": "legacy_reserve_quantile",
            }
            continue
        positions = [index for index, row in enumerate(holdout_exact) if row["fabric"] == fabric]
        if positions:
            multiplier, coverage, qualified = select_tier(
                exact_estimates[positions],
                [holdout_exact[index]["used_ml"] for index in positions],
                multipliers, target,
            )
            basis = "holdout"
        else:
            multiplier, coverage, qualified = global_multiplier, global_coverage, global_qualified
            basis = "global_fallback"
        tiers[fabric] = {
            "multiplier": number(multiplier),
            "coverage": number(coverage),
            "coverage_target": target,
            "holdout_items": len(positions),
            "qualified": bool(qualified),
            "basis": basis,
        }

    records = []
    for row, high_need, vector in zip(candidates, estimates, fabric_columns):
        outside = bool(np.any((vector < ranges[0]) | (vector > ranges[1])))
        tier = tiers.get(row["fabric"])
        multiplier = float(tier["multiplier"]) if tier else 1.0
        qualified = bool(tier["qualified"]) if tier else False
        review = bool(outside or not qualified)
        records.append({
            "id": row["id"],
            "fabric": row["fabric"],
            "queue_hours": row["queue_hours"],
            "expected_fluid_ml": number(high_need),
            "multiplier": number(multiplier),
            "coverage": number(tier["coverage"] if tier else 0.0),
            "tier_qualified": qualified,
            "portion_ml": portion_ml(high_need, multiplier),
            "review": review,
        })

    return {
        "metrics": {
            "holdout_gamma_deviance": number(mean_gamma_deviance(measured, exact_estimates)),
            "holdout_volume_mae_ml": number(np.mean(np.abs(measured - exact_estimates))),
        },
        "diagnostics": {
            "holdout_items": len(test),
            "holdout_exact_items": len(holdout_exact),
            "coverage_target": target,
            "candidate_multipliers": [number(value) for value in sorted(set(multipliers))],
            "fabric_tiers": tiers,
            "holdout_portion_multiplier": number(max(
                (tier["multiplier"] for tier in tiers.values()), default=1.0,
            )),
            "release_source": "pending" if pending else "held-out-replay",
            "late_holdout_ids": sorted(set(late_ids) & {row["id"] for row in test}),
            "censored_history_items": len(history) - len(exact_history),
            "legacy_single_multiplier": legacy_multiplier is not None,
            "reserve_quantile": params.reserve_quantile,
            "portion_multipliers": [number(value) for value in multipliers],
        },
        "records": records,
    }
