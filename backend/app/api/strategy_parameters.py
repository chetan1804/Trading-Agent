"""Choosing a strategy and its parameters in API requests.

GET routes take parameters as a JSON object in one query parameter, for example
``parameters={"fast_window":10,"slow_window":30}``; POST bodies take the same
object as a field. Names and values are checked against the strategy registry,
and every problem is answered with 422.
"""

import json
from collections.abc import Mapping
from typing import Annotated

import pandas as pd
from fastapi import HTTPException, Query
from trading.features.feature_pipeline import add_strategy_columns, engineer_features
from trading.strategies.registry import (
    ParameterValue,
    StrategyMode,
    StrategySpec,
    UnknownStrategyError,
    get_strategy,
)

ParametersQuery = Annotated[
    str | None,
    Query(
        max_length=2000,
        description=(
            'Strategy parameters as a JSON object, e.g. {"fast_window":10}; '
            "omitted ones use their defaults (see GET /api/strategies)"
        ),
    ),
]


def strategy_spec(strategy_id: str, mode: StrategyMode) -> StrategySpec:
    try:
        return get_strategy(strategy_id, mode)
    except UnknownStrategyError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


def parse_parameters_query(text: str | None) -> dict[str, object]:
    if text is None or not text.strip():
        return {}
    try:
        value = json.loads(text)
    except json.JSONDecodeError as error:
        raise HTTPException(
            status_code=422, detail='parameters must be a JSON object, e.g. {"fast_window":10}'
        ) from error
    if not isinstance(value, dict):
        raise HTTPException(
            status_code=422, detail='parameters must be a JSON object, e.g. {"fast_window":10}'
        )
    return value


def resolve_parameters(
    spec: StrategySpec, given: Mapping[str, object] | None
) -> dict[str, ParameterValue]:
    """The strategy's full parameter set; for a rule strategy, also check it builds."""
    try:
        parameters = spec.resolve(given)
        if spec.kind == "rule":
            # Some rules involve two parameters (fast window below slow window).
            spec.build(parameters)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=f"{spec.id}: {error}") from error
    return parameters


def is_default(spec: StrategySpec, parameters: Mapping[str, ParameterValue]) -> bool:
    return dict(parameters) == spec.resolve()


def features_for(
    bars: pd.DataFrame, spec: StrategySpec, parameters: Mapping[str, ParameterValue]
) -> pd.DataFrame:
    """Engineered features plus the windowed columns these parameters read."""
    featured = engineer_features(bars)
    if spec.kind != "rule":
        return featured
    return add_strategy_columns(featured, spec.required_columns(parameters))
