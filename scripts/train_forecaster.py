"""Offline training CLI for versioned Leadlock ConformalDelayForecaster artifacts.

Model training is strictly an offline batch step — the live FastAPI server only loads
pre-trained versioned artifacts and never retrains inside an HTTP request.

Usage:
    .venv/bin/python scripts/train_forecaster.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from leadlock.data_loader import DEFAULT_DATACO_PATH, load_dataco_temporal
from leadlock.forecast import ARTIFACT_PATH, ConformalDelayForecaster


def main() -> None:
    print(f"Loading point-in-time DataCo split from {DEFAULT_DATACO_PATH}...")
    split = load_dataco_temporal(DEFAULT_DATACO_PATH)
    model = ConformalDelayForecaster(target_alpha=0.10, random_seed=42, model_tag="dataco")
    metrics = model.fit(split, shock_days=3.5)
    saved = model.save(ARTIFACT_PATH)
    print(f"Saved versioned model artifact ({model.model_version}) to {saved}")
    print(json.dumps(metrics, indent=2))


if __name__ == "__main__":
    main()
