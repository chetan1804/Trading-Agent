"""Slow calculations must not stop the API from answering other requests."""

import asyncio
import threading

import httpx
import pytest
from app.api.routes import backtests, jobs, strategies
from app.config import Settings
from app.core.cpu_work import run_cpu_bound
from app.main import create_app
from trading.ml.trainer import SignalModelTrainer

TRAINING = {"features": {"x": [1.0, 2.0]}, "labels": [0, 1]}


async def test_run_cpu_bound_returns_results_and_raises_errors() -> None:
    assert await run_cpu_bound(sorted, [2, 3, 1], reverse=True) == [3, 2, 1]
    with pytest.raises(ValueError, match="invalid literal"):
        await run_cpu_bound(int, "not a number")


@pytest.mark.parametrize(
    ("target", "name", "method", "path", "body"),
    [
        (backtests, "_run_with_metrics", "GET", "/api/backtests/run?synthetic=true", None),
        (backtests, "run_walk_forward", "GET", "/api/backtests/walk-forward?synthetic=true", None),
        (strategies, "engineer_features", "GET", "/api/strategies/generate?synthetic=true", None),
        (SignalModelTrainer, "train_with_artifact", "POST", "/api/ml/train", TRAINING),
        (jobs, "execute_job", "POST", "/api/jobs", {"type": "backtest", "synthetic": True}),
    ],
)
async def test_api_answers_while_a_calculation_is_running(
    monkeypatch, target: object, name: str, method: str, path: str, body: dict | None
) -> None:
    started, release = threading.Event(), threading.Event()
    released: list[bool] = []

    def slow_calculation(*args: object, **kwargs: object) -> None:
        started.set()
        # On the event loop this would time out, because nothing could release it.
        released.append(release.wait(timeout=2))
        raise ValueError("stopped by test")

    monkeypatch.setattr(target, name, slow_calculation)
    app = create_app(Settings(app_env="test"))
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        slow = asyncio.create_task(client.request(method, path, json=body))
        while not started.is_set():
            assert not slow.done(), slow.result().text
            await asyncio.sleep(0.01)
        health = await client.get("/health")
        release.set()
        await slow

    assert health.status_code == 200
    assert released == [True]
