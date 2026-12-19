import pytest
from trading.model_monitoring.monitor import CONSTANT_FEATURE, NO_BASELINE_STD, ModelMonitor


def _observations(value: float, count: int = ModelMonitor.minimum_observations) -> list:
    return [
        {"features": {"feature_a": value}, "prediction": index % 2, "actual_label": None}
        for index in range(count)
    ]


def test_model_monitor_reports_metrics_from_recorded_observations() -> None:
    monitor = ModelMonitor()
    observations = [
        {
            "features": {"feature_a": 3.0},
            "prediction": 1,
            "actual_label": 1,
        },
        {
            "features": {"feature_a": 3.0},
            "prediction": 0,
            "actual_label": 1,
        },
    ]

    report = monitor.evaluate_observations({"feature_a": 2.0}, observations, {"feature_a": 4.0})

    assert report["status"] == "collecting"
    assert report["observation_count"] == 2
    assert report["labeled_count"] == 2
    assert report["feature_drift"]["feature_a"] == 0.25
    assert report["feature_drift_unit"] == "baseline_std"
    assert report["accuracy"] == 0.5


def test_model_monitor_does_not_invent_metrics_without_observations() -> None:
    report = ModelMonitor().evaluate_observations({}, [])

    assert report["status"] == "unavailable"
    assert report["accuracy"] is None
    assert report["feature_drift"] is None
    assert report["drift_thresholds"] == {"warning": 0.5, "critical": 1.0}


@pytest.mark.parametrize(
    ("live_value", "status"),
    [(2.0 + 0.49, "healthy"), (2.0 + 0.5, "warning"), (2.0 - 1.0, "critical")],
)
def test_model_monitor_flags_drift_in_baseline_standard_deviations(
    live_value: float, status: str
) -> None:
    report = ModelMonitor().evaluate_observations(
        {"feature_a": 2.0}, _observations(live_value), {"feature_a": 1.0}
    )

    assert report["status"] == status
    assert report["accuracy"] is None


def test_drift_is_scaled_by_spread_not_by_the_size_of_the_mean() -> None:
    monitor = ModelMonitor()
    # A daily return moving from 0.001 to 0.002 is tiny next to its spread.
    returns = monitor.evaluate_observations(
        {"feature_a": 0.001}, _observations(0.002), {"feature_a": 0.02}
    )
    # A price moving from 1,000 to 1,200 is a large move for a tight range.
    prices = monitor.evaluate_observations(
        {"feature_a": 1_000.0}, _observations(1_200.0), {"feature_a": 50.0}
    )

    assert returns["status"] == "healthy"
    assert returns["feature_drift"]["feature_a"] == pytest.approx(0.05)
    assert prices["status"] == "critical"
    assert prices["feature_drift"]["feature_a"] == pytest.approx(4.0)


def test_drift_is_unavailable_without_a_usable_baseline_spread() -> None:
    monitor = ModelMonitor()

    older_model = monitor.evaluate_observations({"feature_a": 2.0}, _observations(9.0))
    constant = monitor.evaluate_observations(
        {"feature_a": 2.0}, _observations(9.0), {"feature_a": 0.0}
    )

    for report, reason in ((older_model, NO_BASELINE_STD), (constant, CONSTANT_FEATURE)):
        assert report["status"] == "healthy"
        assert report["feature_drift"] is None
        assert report["feature_drift_unavailable"] == {"feature_a": reason}


def test_model_monitor_ignores_malformed_observation_fields() -> None:
    observations = [
        {"features": {"feature_a": "not-a-number"}, "prediction": "bad", "actual_label": None},
        {"features": None, "prediction": 1, "actual_label": "bad"},
        {"features": {"feature_a": 2.2}, "prediction": 1, "actual_label": 1},
    ]

    report = ModelMonitor().evaluate_observations(
        {"feature_a": 2.0, "invalid": "Infinity"},
        observations,
        {"feature_a": 0.5, "invalid": 1.0},
    )

    assert report["observation_count"] == 3
    assert report["labeled_count"] == 1
    assert report["feature_drift"] == {"feature_a": pytest.approx(0.4)}
    assert report["accuracy"] == 1.0
