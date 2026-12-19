from __future__ import annotations

import math
from typing import Any

from sklearn.metrics import accuracy_score, precision_score, recall_score

NO_BASELINE_STD = (
    "the model was trained before feature standard deviations were recorded; "
    "retrain it to enable drift alerts"
)
CONSTANT_FEATURE = "the feature was constant in the training data"


class ModelMonitor:
    minimum_observations = 20
    # Drift is the shift of the live feature mean, in training standard deviations.
    # With 20 observations the live mean alone varies by about 0.22 of them.
    drift_warning_std = 0.5
    drift_critical_std = 1.0

    def evaluate_observations(
        self,
        baseline_means: dict[str, float],
        observations: list[dict[str, object]],
        baseline_stds: dict[str, float] | None = None,
    ) -> dict[str, object]:
        drift_fields = {
            "feature_drift_unit": "baseline_std",
            "drift_thresholds": {
                "warning": self.drift_warning_std,
                "critical": self.drift_critical_std,
            },
        }
        if not observations:
            return {
                "status": "unavailable",
                "reason": "No prediction observations have been recorded.",
                "observation_count": 0,
                "labeled_count": 0,
                "feature_drift": None,
                "feature_drift_unavailable": None,
                **drift_fields,
                "accuracy": None,
                "precision": None,
                "recall": None,
            }

        if len(observations) < self.minimum_observations:
            status = "collecting"
        else:
            status = "healthy"

        feature_drift: dict[str, float] = {}
        drift_unavailable: dict[str, str] = {}
        for feature, baseline_mean in baseline_means.items():
            baseline = self._finite_float(baseline_mean)
            if baseline is None:
                continue
            if not baseline_stds:
                drift_unavailable[feature] = NO_BASELINE_STD
                continue
            baseline_std = self._finite_float(baseline_stds.get(feature))
            if baseline_std is None:
                drift_unavailable[feature] = NO_BASELINE_STD
                continue
            if baseline_std <= 1e-12:
                drift_unavailable[feature] = CONSTANT_FEATURE
                continue
            live_values = []
            for row in observations:
                features = row.get("features")
                if not isinstance(features, dict) or feature not in features:
                    continue
                live_value = self._finite_float(features[feature])
                if live_value is not None:
                    live_values.append(live_value)
            if live_values:
                live_mean = sum(live_values) / len(live_values)
                feature_drift[feature] = abs(live_mean - baseline) / baseline_std

        max_drift = max(feature_drift.values(), default=0.0)
        if len(observations) >= self.minimum_observations:
            if max_drift >= self.drift_critical_std:
                status = "critical"
            elif max_drift >= self.drift_warning_std:
                status = "warning"

        labeled = []
        for row in observations:
            actual = self._finite_float(row.get("actual_label"))
            predicted = self._finite_float(row.get("prediction"))
            if actual is not None and predicted is not None:
                labeled.append((int(actual), int(predicted)))
        metrics: dict[str, float | None] = {
            "accuracy": None,
            "precision": None,
            "recall": None,
        }
        if labeled:
            actual = [pair[0] for pair in labeled]
            predicted = [pair[1] for pair in labeled]
            metrics = {
                "accuracy": float(accuracy_score(actual, predicted)),
                "precision": float(precision_score(actual, predicted, zero_division=0)),
                "recall": float(recall_score(actual, predicted, zero_division=0)),
            }
            if len(labeled) >= self.minimum_observations:
                if metrics["accuracy"] is not None and metrics["accuracy"] < 0.6:
                    status = "critical"
                elif (
                    metrics["accuracy"] is not None
                    and metrics["accuracy"] < 0.75
                    and status == "healthy"
                ):
                    status = "warning"

        return {
            "status": status,
            "observation_count": len(observations),
            "labeled_count": len(labeled),
            "feature_drift": feature_drift or None,
            "feature_drift_unavailable": drift_unavailable or None,
            **drift_fields,
            **metrics,
        }

    @staticmethod
    def _finite_float(value: Any) -> float | None:
        if value is None:
            return None
        try:
            parsed = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return parsed if math.isfinite(parsed) else None
