from __future__ import annotations

import hashlib
import json
import pickle
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Literal

import numpy as np
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, f1_score, precision_score, recall_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler


class SignalModelTrainer:
    def fit_artifact(
        self,
        *,
        features: dict[str, Sequence[float]],
        labels: Sequence[int],
        model_type: Literal["logistic_regression", "random_forest"] = "logistic_regression",
    ) -> bytes:
        """Fit on exactly the supplied chronological training rows, without a held-out split."""
        if not features:
            raise ValueError("features must not be empty")
        if not labels:
            raise ValueError("labels must not be empty")
        feature_names = list(features)
        rows = len(next(iter(features.values())))
        if any(len(values) != rows for values in features.values()) or len(labels) != rows:
            raise ValueError("all feature columns and labels must have the same length")
        x = np.column_stack([np.asarray(features[name], dtype=float) for name in feature_names])
        if not np.isfinite(x).all():
            raise ValueError("features must contain only finite values")
        raw_labels = np.asarray(labels)
        if not np.isin(raw_labels, [0, 1]).all():
            raise ValueError("labels must be binary values 0 or 1")
        y = raw_labels.astype(int)
        if np.unique(y).size < 2:
            raise ValueError("training labels must contain both binary classes")

        if model_type == "logistic_regression":
            classifier = LogisticRegression(max_iter=1000, random_state=42)
            scaler: StandardScaler | str = StandardScaler()
        elif model_type == "random_forest":
            classifier = RandomForestClassifier(
                n_estimators=200,
                max_depth=8,
                min_samples_leaf=2,
                random_state=42,
                n_jobs=1,
            )
            scaler = "passthrough"
        else:
            raise ValueError("model_type must be logistic_regression or random_forest")
        model = Pipeline([("scaler", scaler), ("classifier", classifier)])
        model.fit(x, y)
        return pickle.dumps(model, protocol=pickle.HIGHEST_PROTOCOL)

    def train(
        self,
        *,
        features: dict[str, Sequence[float]],
        labels: Sequence[int],
        model_type: Literal["logistic_regression", "random_forest"] = "logistic_regression",
        train_fraction: float = 0.6,
        validation_fraction: float = 0.2,
    ) -> dict[str, object]:
        summary, _ = self.train_with_artifact(
            features=features,
            labels=labels,
            model_type=model_type,
            train_fraction=train_fraction,
            validation_fraction=validation_fraction,
        )
        return summary

    def train_with_artifact(
        self,
        *,
        features: dict[str, Sequence[float]],
        labels: Sequence[int],
        model_type: Literal["logistic_regression", "random_forest"] = "logistic_regression",
        train_fraction: float = 0.6,
        validation_fraction: float = 0.2,
    ) -> tuple[dict[str, object], bytes]:
        if not features:
            raise ValueError("features must not be empty")
        if not labels:
            raise ValueError("labels must not be empty")
        if not 0 < train_fraction < 1:
            raise ValueError("train_fraction must be between 0 and 1")
        if not 0 < validation_fraction < 1 or train_fraction + validation_fraction >= 1:
            raise ValueError("train and validation fractions must leave rows for testing")

        feature_names = list(features)
        rows = len(next(iter(features.values())))
        if any(len(values) != rows for values in features.values()):
            raise ValueError("all feature columns must have the same length")
        if len(labels) != rows:
            raise ValueError("labels length must match feature row count")

        x = np.column_stack([np.asarray(features[name], dtype=float) for name in feature_names])
        if not np.isfinite(x).all():
            raise ValueError("features must contain only finite values")
        raw_labels = np.asarray(labels)
        if not np.isin(raw_labels, [0, 1]).all():
            raise ValueError("labels must be binary values 0 or 1")
        y = raw_labels.astype(int)

        train_end = int(rows * train_fraction)
        validation_end = train_end + int(rows * validation_fraction)
        if train_end < 2 or validation_end <= train_end or validation_end >= rows:
            raise ValueError("not enough rows for chronological train/validation/test splits")
        x_train, y_train = x[:train_end], y[:train_end]
        x_validation, y_validation = x[train_end:validation_end], y[train_end:validation_end]
        x_test, y_test = x[validation_end:], y[validation_end:]
        if np.unique(y_train).size < 2:
            raise ValueError("training labels must contain both binary classes")

        if model_type == "logistic_regression":
            scaler: StandardScaler | str = StandardScaler()
            classifier = LogisticRegression(max_iter=1000, random_state=42)
            estimator_parameters: dict[str, object] = {"max_iter": 1000, "random_state": 42}
        elif model_type == "random_forest":
            scaler = "passthrough"
            classifier = RandomForestClassifier(
                n_estimators=200,
                max_depth=8,
                min_samples_leaf=2,
                random_state=42,
                n_jobs=1,
            )
            estimator_parameters = {
                "n_estimators": 200,
                "max_depth": 8,
                "min_samples_leaf": 2,
                "random_state": 42,
                "n_jobs": 1,
            }
        else:
            raise ValueError("model_type must be logistic_regression or random_forest")
        model = Pipeline([("scaler", scaler), ("classifier", classifier)])
        model.fit(x_train, y_train)
        validation_predictions = model.predict(x_validation)
        test_predictions = model.predict(x_test)

        def calculate_metrics(actual: np.ndarray, predicted: np.ndarray) -> dict[str, float]:
            return {
                "accuracy": float(accuracy_score(actual, predicted)),
                "precision": float(precision_score(actual, predicted, zero_division=0)),
                "recall": float(recall_score(actual, predicted, zero_division=0)),
                "f1_score": float(f1_score(actual, predicted, zero_division=0)),
            }

        dataset_digest = hashlib.sha256(
            json.dumps(
                {
                    "features": feature_names,
                    "x": x.tolist(),
                    "y": y.tolist(),
                },
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        dataset_version = f"sha256:{dataset_digest}"
        model_configuration = json.dumps(
            {
                "model_type": model_type,
                "parameters": estimator_parameters,
                "train_fraction": train_fraction,
                "validation_fraction": validation_fraction,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        model_digest = hashlib.sha256(
            f"{dataset_digest}:{model_configuration}".encode()
        ).hexdigest()
        model_version = f"{model_type.replace('_', '-')}-{model_digest[:12]}"
        classifier = model.named_steps["classifier"]

        summary: dict[str, object] = {
            "status": "ok",
            "model_type": model_type,
            "model_version": model_version,
            "dataset_version": dataset_version,
            "training_date": datetime.now(UTC).isoformat(),
            "feature_names": feature_names,
            "hyperparameters": {
                "scaler": "StandardScaler" if model_type == "logistic_regression" else None,
                "classifier": (
                    "LogisticRegression"
                    if model_type == "logistic_regression"
                    else "RandomForestClassifier"
                ),
                **estimator_parameters,
                "train_fraction": train_fraction,
                "validation_fraction": validation_fraction,
            },
            "metrics": calculate_metrics(y_test, test_predictions),
            "validation_metrics": calculate_metrics(y_validation, validation_predictions),
            "split_rows": {
                "train": int(len(y_train)),
                "validation": int(len(y_validation)),
                "test": int(len(y_test)),
            },
            "feature_baseline": {
                name: float(np.mean(x_train[:, index])) for index, name in enumerate(feature_names)
            },
            # Sample standard deviations; model monitoring measures drift in these units.
            "feature_baseline_std": {
                name: float(np.std(x_train[:, index], ddof=1)) if len(x_train) > 1 else 0.0
                for index, name in enumerate(feature_names)
            },
            "classes": classifier.classes_.tolist(),
        }
        return summary, pickle.dumps(model, protocol=pickle.HIGHEST_PROTOCOL)

    @staticmethod
    def predict(artifact: bytes, *, feature_names: list[str], features: dict[str, float]) -> int:
        model = SignalModelTrainer._load_model(
            artifact, feature_names=feature_names, features=features
        )
        return int(model.predict(SignalModelTrainer._feature_row(feature_names, features))[0])

    @staticmethod
    def predict_probability(
        artifact: bytes, *, feature_names: list[str], features: dict[str, float]
    ) -> float:
        """Return the estimated probability for the positive (label 1) class."""
        if set(features) != set(feature_names):
            raise ValueError("features must match the registered model feature names")
        rows = SignalModelTrainer._feature_row(feature_names, features)
        return SignalModelTrainer.predict_probabilities(artifact, rows)[0]

    @staticmethod
    def predict_probabilities(artifact: bytes, rows: np.ndarray) -> list[float]:
        """Return the positive (label 1) class probability for each row.

        Columns must be in the model's feature order. The model is loaded once for
        all rows, so use this instead of calling `predict_probability` in a loop.
        """
        if not np.isfinite(rows).all():
            raise ValueError("features must contain only finite values")
        if len(rows) == 0:
            return []
        # Only internally generated registry artifacts are loaded here.
        model = pickle.loads(artifact)
        classes = list(model.classes_)
        if 1 not in classes:
            raise ValueError("registered model does not support positive-class probabilities")
        return model.predict_proba(rows)[:, classes.index(1)].tolist()

    @staticmethod
    def _feature_row(feature_names: list[str], features: dict[str, float]) -> np.ndarray:
        return np.asarray([[features[name] for name in feature_names]], dtype=float)

    @staticmethod
    def _load_model(artifact: bytes, *, feature_names: list[str], features: dict[str, float]):
        if set(features) != set(feature_names):
            raise ValueError("features must match the registered model feature names")
        values = np.asarray([[features[name] for name in feature_names]], dtype=float)
        if not np.isfinite(values).all():
            raise ValueError("features must contain only finite values")
        # Only internally generated registry artifacts are loaded here.
        return pickle.loads(artifact)
