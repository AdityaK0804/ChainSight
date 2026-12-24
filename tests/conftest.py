"""Pytest fixtures enabling clean out-of-the-box test runs on fresh clones without binary artifacts."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from api.routers.auth import reset_login_rate_limiter
from api.services.forecasting import set_forecaster_for_tests
from leadlock.data_loader import RawOrderRow, build_point_in_time_split
from leadlock.forecast import ARTIFACT_PATH, ConformalDelayForecaster


def _build_synthetic_test_forecaster() -> ConformalDelayForecaster:
    """Train a tiny deterministic forecaster on synthetic data when the offline DataCo pickle is absent."""
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    modes = ["Standard Class", "Second Class", "First Class"]
    regions = ["China", "Germany", "India", "US"]
    cats = ["Electronics", "Mechanical", "General"]
    rows = []
    for i in range(260):
        placed = base + timedelta(days=i // 2)
        sched = 10 + (i % 5)
        delay = float((i % 7) - 1)
        delivered = placed + timedelta(days=max(1, int(sched + delay)))
        qty = float(50 + (i % 10) * 10)
        price = float(18.0 + (i % 6) * 5.0)
        rows.append(
            RawOrderRow(
                group_id=f"SYN-PO-{i:04d}",
                order_ts=placed,
                outcome_ts=delivered,
                scheduled_days=float(sched),
                delay_days=delay,
                is_late=1 if delay > 0 else 0,
                shipping_mode=modes[i % len(modes)],
                corridor_region=regions[i % len(regions)],
                product_category=cats[i % len(cats)],
                quantity=qty,
                unit_price=price,
                order_total=qty * price,
            )
        )
    split = build_point_in_time_split(
        rows,
        dataset_name="synthetic_ci_fixture",
        known_modes=modes,
        dataset_sha256="synthetic",
        dataset_file="in_memory",
    )
    model = ConformalDelayForecaster(target_alpha=0.10, random_seed=42, model_tag="synthetic_ci")
    model.fit(split, shock_days=3.0)
    return model


@pytest.fixture(scope="session", autouse=True)
def ensure_forecaster_for_fresh_clone():
    """Provide an in-memory synthetic forecaster when running on a fresh clone without artifacts/."""
    if not ARTIFACT_PATH.exists():
        set_forecaster_for_tests(_build_synthetic_test_forecaster())
    yield


@pytest.fixture(autouse=True)
def clear_auth_rate_limits():
    """Keep login brute-force rate-limit buckets isolated across tests."""
    reset_login_rate_limiter()
    yield
    reset_login_rate_limiter()
