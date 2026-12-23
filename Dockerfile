FROM python:3.13-slim-bookworm AS builder
COPY --from=rust:1.89-slim-bookworm /usr/local/rustup /usr/local/rustup
COPY --from=rust:1.89-slim-bookworm /usr/local/cargo /usr/local/cargo
ENV RUSTUP_HOME=/usr/local/rustup CARGO_HOME=/usr/local/cargo PATH="/usr/local/cargo/bin:$PATH"
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev && rm -rf /var/lib/apt/lists/*
COPY rust/leadlock_sim /kernel
RUN pip wheel --no-cache-dir --wheel-dir /wheels /kernel

FROM python:3.13-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
COPY --from=builder /wheels /wheels
RUN sed '/# Dev,/,$d' requirements.txt > runtime.txt && pip install --no-cache-dir -r runtime.txt lightgbm==4.7.0 scikit-learn==1.10.0 numpy==2.5.5 scipy==1.18.1 /wheels/*.whl && rm -rf /wheels
COPY api api
COPY leadlock leadlock
COPY scripts/serve_cloud.py .
RUN useradd --create-home appuser && mkdir -p leadlock/artifacts && chown appuser leadlock/artifacts
USER appuser
CMD ["python", "serve_cloud.py"]
