from __future__ import annotations

import math
from typing import Any

from sklearn.metrics import accuracy_score, precision_score, recall_score


class ModelMonitor:
    minimum_observations = 20

    def evaluate_observations(
        self,
        baseline_means: dict[str, float],
        observations: list[dict[str, object]],
    ) -> dict[str, object]:
        if not observations:
            return {
                "status": "unavailable",
                "reason": "No prediction observations have been recorded.",
                "observation_count": 0,
                "labeled_count": 0,
                "feature_drift": None,
                "accuracy": None,
                "precision": None,
                "recall": None,
            }

        if len(observations) < self.minimum_observations:
            status = "collecting"
        else:
            status = "healthy"

        feature_drift: dict[str, float] = {}
        for feature, baseline_mean in baseline_means.items():
            baseline = self._finite_float(baseline_mean)
            if baseline is None:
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
                feature_drift[feature] = abs(live_mean - baseline) / max(
                    abs(baseline), 1e-9
                )

        max_drift = max(feature_drift.values(), default=0.0)
        if len(observations) >= self.minimum_observations:
            if max_drift > 0.25:
                status = "critical"
            elif max_drift > 0.1:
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
