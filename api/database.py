"""SQLAlchemy database configuration + additive schema migrations (SQLite local / Postgres cloud)."""

from __future__ import annotations

import os
from typing import Generator, Iterable, Tuple

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


def get_database_url() -> str:
    url = os.getenv("LEADLOCK_DATABASE_URL") or os.getenv("DATABASE_URL") or "sqlite:///./leadlock.db"
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    return url


def create_db_engine(db_url: str | None = None):
    url = db_url or get_database_url()
    # SQLAlchemy 2.1 defaults to psycopg3. The deployed driver is psycopg2.
    if url.startswith(("postgres://", "postgresql://")):
        url = "postgresql+psycopg2://" + url.split("://", 1)[1]
    connect_args = {"check_same_thread": False, "timeout": 15} if url.startswith("sqlite") else {}
    # Neon can suspend idle compute. Discard stale connections before a request starts.
    pool = {"pool_pre_ping": True, "pool_size": 3, "max_overflow": 3} if url.startswith("postgresql") else {}
    eng = create_engine(url, connect_args=connect_args, future=True, **pool)
    if url.startswith("sqlite"):

        @event.listens_for(eng, "connect")
        def _set_sqlite_pragmas(dbapi_conn, _conn_record):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute("PRAGMA busy_timeout=5000;")
            cur.close()

    return eng


engine = create_db_engine()
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)


class Base(DeclarativeBase):
    pass


# Idempotent additive migrations for upgrading existing SQLite/Postgres databases safely
_ADDITIVE_COLUMN_MIGRATIONS: Tuple[Tuple[str, str, str], ...] = (
    ("ll_users", "email_verified", "BOOLEAN DEFAULT FALSE"),
    ("ll_skus", "category", "VARCHAR(100) DEFAULT 'General'"),
    ("ll_purchase_orders", "shipping_mode", "VARCHAR(64) DEFAULT 'Standard Class'"),
    ("ll_purchase_orders", "order_placed_at", "TIMESTAMP"),
    ("ll_purchase_orders", "predicted_raw_q90_delay", "FLOAT"),
    ("ll_purchase_orders", "predicted_conformal_margin", "FLOAT"),
    ("ll_purchase_orders", "predicted_p90_bound", "FLOAT"),
    ("ll_purchase_orders", "forecast_model_version", "VARCHAR(80) DEFAULT ''"),
    ("ll_purchase_orders", "forecast_schema_version", "VARCHAR(40) DEFAULT ''"),
    ("ll_purchase_orders", "forecast_predicted_at", "TIMESTAMP"),
    ("ll_purchase_orders", "feedback_closed", "BOOLEAN DEFAULT FALSE"),
    ("ll_purchase_orders", "completed_at", "TIMESTAMP"),
    ("ll_purchase_orders", "expected_arrival_at", "TIMESTAMP"),
    ("ll_purchase_orders", "parent_po_number", "VARCHAR(64)"),
    ("ll_purchase_orders", "source_proposal_id", "INTEGER"),
    ("ll_receipts", "receipt_idempotency_key", "VARCHAR(128)"),
    ("ll_receipts", "received_at", "TIMESTAMP"),
    ("ll_decision_proposals", "plan_version", "INTEGER DEFAULT 1"),
    ("ll_decision_proposals", "critic_verdict", "VARCHAR(32) DEFAULT 'VERIFIED'"),
    ("ll_decision_proposals", "action_permissions", "JSON"),
    ("ll_decision_proposals", "execution_status", "VARCHAR(32) DEFAULT 'not_started'"),
    ("ll_decision_proposals", "approved_plan_signature", "VARCHAR(64) DEFAULT ''"),
    ("ll_decision_proposals", "input_snapshot_json", "JSON"),
    ("ll_decision_proposals", "processing_started_at", "TIMESTAMP"),
    ("ll_decision_proposals", "processing_lease_expires_at", "TIMESTAMP"),
    ("ll_execution_outbox", "lease_token", "VARCHAR(64)"),
    ("ll_execution_outbox", "lease_expires_at", "TIMESTAMP"),
    ("ll_execution_outbox", "mirror_applied", "BOOLEAN DEFAULT FALSE"),
    ("ll_connector_configs", "zoho_refresh_token", "VARCHAR(512) DEFAULT ''"),
    ("ll_connector_configs", "zoho_client_id", "VARCHAR(200) DEFAULT ''"),
    ("ll_connector_configs", "zoho_client_secret", "VARCHAR(256) DEFAULT ''"),
    ("ll_connector_configs", "zoho_accounts_url", "VARCHAR(200) DEFAULT 'https://accounts.zoho.in'"),
    ("ll_connector_configs", "zoho_token_expires_at", "TIMESTAMP"),
    ("ll_connector_configs", "zoho_item_id_map", "JSON"),
    ("ll_connector_configs", "zoho_warehouse_id_map", "JSON"),
    ("ll_connector_configs", "zoho_vendor_id_map", "JSON"),
)


def run_migrations(target_engine=None, migrations: Iterable[Tuple[str, str, str]] = _ADDITIVE_COLUMN_MIGRATIONS) -> None:
    """Apply safe additive column migrations if an existing DB predates newer ORM columns."""
    eng = target_engine or engine
    insp = inspect(eng)
    existing_tables = set(insp.get_table_names())
    with eng.begin() as conn:
        for table_name, col_name, col_ddl in migrations:
            if table_name not in existing_tables:
                continue
            existing_cols = {c["name"] for c in insp.get_columns(table_name)}
            if col_name not in existing_cols:
                conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_ddl}"))
        if "ll_connector_configs" in existing_tables:
            conn.execute(
                text(
                    "UPDATE ll_connector_configs SET webhook_signing_secret = '' "
                    "WHERE webhook_signing_secret = 'leadlock-webhook-secret'"
                )
            )


def init_db(target_engine=None) -> None:
    from . import models  # noqa: F401

    eng = target_engine or engine
    Base.metadata.create_all(bind=eng)
    run_migrations(eng)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
