"""Start the hosted API with a trusted offline model and a persistent database."""
import base64
import hashlib
import os
import zlib
from pathlib import Path

import uvicorn


def main():
    if len(os.environ.get("LEADLOCK_JWT_SECRET", "")) < 32:
        raise RuntimeError("Set a strong LEADLOCK_JWT_SECRET before deployment.")
    if not os.environ.get("LEADLOCK_DATABASE_URL", "").startswith(("postgresql://", "postgres://")):
        raise RuntimeError("Hosted workspaces require a PostgreSQL database.")
    if not os.environ.get("LEADLOCK_CORS_ORIGINS", "").startswith("https://"):
        raise RuntimeError("Configure the HTTPS frontend origin.")

    from leadlock.forecast import ARTIFACT_PATH
    from leadlock.optimizer import RUST_KERNEL_AVAILABLE

    if not RUST_KERNEL_AVAILABLE:
        raise RuntimeError("The hosted service requires the native simulation kernel.")
    encoded = Path("/etc/secrets/forecast.b64").read_bytes()
    model = zlib.decompress(base64.b64decode(encoded))
    if hashlib.sha256(model).hexdigest() != os.environ["LEADLOCK_MODEL_SHA256"]:
        raise RuntimeError("Forecast artifact checksum mismatch.")
    ARTIFACT_PATH.write_bytes(model)

    from api.main import app, get_forecaster

    get_forecaster()
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "10000")), workers=1)


if __name__ == "__main__":
    main()
