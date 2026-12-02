"""Algorithm tests: censored Gamma fit, per-fabric tiers, coverage and cups."""

import copy

import numpy as np
import pytest

from src.domain import algorithm
from src.domain.contract import Parameters
from src.domain.fixture import sample_rows


def rows():
    return sample_rows()


def censor(rows_, identifiers, fraction):
    changed = copy.deepcopy(rows_)
    for row in changed:
        if row["id"] in identifiers:
            row["used_ml"] = round(row["used_ml"] * fraction, 1)
            row["censored"] = 1
    return changed


def test_baseline_fit_metrics_and_per_fabric_tiers():
    result = algorithm.evaluate(rows(), Parameters())
    assert result["metrics"]["holdout_gamma_deviance"] <= 0.065
    tiers = result["diagnostics"]["fabric_tiers"]
    assert set(tiers) == {"weave", "canvas", "microfiber"}
    for tier in tiers.values():
        assert tier["qualified"]
        assert tier["coverage"] >= tier["coverage_target"]
        assert 1.0 <= tier["multiplier"] <= 2.0
    assert result["diagnostics"]["holdout_portion_multiplier"] >= 1.0


def test_smallest_qualifying_multiplier_is_selected():
    estimates = [100.0, 100.0, 100.0, 100.0]
    measured = [90.0, 95.0, 100.0, 110.0]  # cups 100,100,100,125 at 1.0
    multiplier, coverage, qualified = algorithm.select_tier(
        estimates, measured, algorithm.DEFAULT_MULTIPLIERS, 0.9,
    )
    assert qualified
    # At 1.0, three of four are covered; 1.05 keeps 100/105 -> 100, 100, 100, 125.
    assert multiplier == 1.05
    assert coverage >= 0.9


def test_unreachable_coverage_is_marked_unqualified():
    estimates = [25.0]
    measured = [500.0]
    multiplier, coverage, qualified = algorithm.select_tier(
        estimates, measured, [1.0, 1.5, 2.0], 0.9,
    )
    assert not qualified
    assert multiplier == 2.0
    assert coverage == 0.0


def test_censored_history_rows_are_kept_and_do_not_raise():
    censored = censor(rows(), {"cloth-001", "cloth-004", "cloth-010", "cloth-020", "cloth-030"}, 0.4)
    result = algorithm.evaluate(censored, Parameters())
    assert result["diagnostics"]["censored_history_items"] == 5
    assert result["metrics"]["holdout_gamma_deviance"] > 0
    assert len(result["records"]) == 30


def test_censored_lower_bounds_shift_estimates_upward():
    exact = algorithm.evaluate(rows(), Parameters())
    censored = censor(rows(), {"cloth-002", "cloth-005", "cloth-008", "cloth-011"}, 0.4)
    fitted = algorithm.evaluate(censored, Parameters())
    # Lower bounds that are far below the actual use pull the mean up.
    assert np.mean([record["expected_fluid_ml"] for record in fitted["records"]]) >= np.mean(
        [record["expected_fluid_ml"] for record in exact["records"]],
    ) * 0.99


def test_late_records_move_into_holdout():
    history = [{**row} for row in rows() if row["observed"]]
    late = [history[0]["id"], history[1]["id"]]
    train, holdout = algorithm.split_holdout(history, late)
    assert {row["id"] for row in holdout} >= set(late)
    assert not ({row["id"] for row in train} & set(late))
    assert len(train) + len(holdout) == len(history)


def test_legacy_single_multiplier_parameter_still_works():
    result = algorithm.evaluate(rows(), Parameters(reserve_quantile=0.8))
    assert result["diagnostics"]["legacy_single_multiplier"] is True
    assert "reserve_quantile" in result["diagnostics"]


def test_pending_rows_must_have_zero_used_ml():
    broken = rows()
    broken[-1]["used_ml"] = 10.0
    with pytest.raises(ValueError):
        algorithm.evaluate(broken, Parameters())


def test_pending_censor_flag_is_rejected():
    broken = rows()
    broken[-1]["censored"] = 1
    with pytest.raises(ValueError):
        algorithm.evaluate(broken, Parameters())


def test_too_few_history_rows_is_rejected():
    small = rows()[:20]
    with pytest.raises(ValueError):
        algorithm.evaluate(small, Parameters())


def test_portion_cups_round_up_and_never_zero():
    assert algorithm.portion_ml(0.1, 1.0) == 25
    assert algorithm.portion_ml(100.0, 1.0) == 100
    assert algorithm.portion_ml(101.0, 1.0) == 125
    assert algorithm.portion_ml(100.0, 1.15) == 125
