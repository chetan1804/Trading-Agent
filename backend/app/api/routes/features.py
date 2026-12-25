from fastapi import APIRouter, Query, Request
from trading.features.feature_pipeline import engineer_features

from app.api.symbols import SymbolParam
from app.services.market_bars import current_time, load_bars

router = APIRouter(prefix="/api", tags=["features"])


@router.get("/features/engineer")
async def engineer_feature_snapshot(
    request: Request,
    symbol: SymbolParam = "RELIANCE.NS",
    limit: int = Query(default=20, ge=1, le=200),
    synthetic: bool = Query(default=False, description="Use illustrative synthetic bars"),
) -> dict[str, object]:
    market_bars = load_bars(
        request.app.state, symbol.upper(), synthetic=synthetic, synthetic_periods=max(limit, 50)
    )
    engineered = engineer_features(market_bars.frame())
    latest = engineered.tail(limit).reset_index(drop=True)
    excluded = {
        "timestamp",
        "symbol",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "data_source",
    }
    feature_columns = [column for column in latest.columns if column not in excluded]

    return {
        "symbol": symbol.upper(),
        **market_bars.labels(current_time(request.app.state)),
        "count": int(len(latest)),
        "feature_columns": feature_columns,
        "rows": [
            {
                "timestamp": row["timestamp"].isoformat(),
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": int(row["volume"]),
                **{
                    name: float(row[name]) if isinstance(row[name], (int, float)) else row[name]
                    for name in feature_columns
                    if name in row
                },
            }
            for row in latest.to_dict(orient="records")
        ],
    }
