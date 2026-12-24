"""Generic HMAC-Signed Webhook Connector (SAP/Odoo/NetSuite/Cin7) & Standalone CSV Connector."""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import math
import uuid
from typing import Any, Dict, List, Optional

import httpx

from .base import BaseERPConnector, ERPWriteResult

FORBIDDEN_DEFAULT_WEBHOOK_SECRET = "leadlock-webhook-secret"


class GenericWebhookConnector(BaseERPConnector):
    """Pushes HMAC-SHA256 signed JSON actions to any ERP webhook endpoint (SAP/Odoo/NetSuite/Cin7)."""

    name = "generic_webhook"

    def __init__(
        self,
        webhook_url: str,
        signing_secret: str,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        cleaned_secret = (signing_secret or "").strip()
        if not cleaned_secret or cleaned_secret == FORBIDDEN_DEFAULT_WEBHOOK_SECRET:
            raise ValueError("A non-empty, non-default webhook signing_secret is required.")
        self.webhook_url = webhook_url
        self.signing_secret = cleaned_secret
        self.transport = transport

    def _sign(self, body_bytes: bytes) -> str:
        return hmac.new(self.signing_secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()

    async def _emit(self, operation: str, payload: Dict[str, Any], idempotency_key: str) -> ERPWriteResult:
        envelope = {"operation": operation, "idempotency_key": idempotency_key, "data": payload}
        raw = json.dumps(envelope, sort_keys=True).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "X-Leadlock-Signature": self._sign(raw),
            "X-Idempotency-Key": idempotency_key,
        }
        async with httpx.AsyncClient(transport=self.transport, timeout=10.0) as client:
            res = await client.post(self.webhook_url, content=raw, headers=headers)
            ok = 200 <= res.status_code < 300
            return ERPWriteResult(
                ok=ok,
                connector=self.name,
                operation=operation,
                idempotency_key=idempotency_key,
                external_reference_id=f"WHK-{uuid.uuid4().hex[:8].upper()}" if ok else None,
                endpoint=f"POST {self.webhook_url}",
                payload=envelope,
                error=None if ok else f"HTTP {res.status_code}",
            )

    async def fetch_open_pos(self) -> List[Dict[str, Any]]:
        return []

    async def fetch_warehouse_balances(self) -> List[Dict[str, Any]]:
        return []

    async def create_warehouse_transfer(
        self, sku: str, source_warehouse: str, dest_warehouse: str, quantity: int, idempotency_key: str
    ) -> ERPWriteResult:
        return await self._emit(
            "create_warehouse_transfer",
            {"sku": sku, "source": source_warehouse, "destination": dest_warehouse, "quantity": quantity},
            idempotency_key,
        )

    async def create_split_purchase_order(
        self,
        sku: str,
        backup_supplier_id: str,
        quantity: int,
        unit_price: float,
        expected_delivery_iso: str,
        idempotency_key: str,
    ) -> ERPWriteResult:
        return await self._emit(
            "create_split_purchase_order",
            {
                "sku": sku,
                "backup_supplier_id": backup_supplier_id,
                "quantity": quantity,
                "unit_price": unit_price,
                "expected_delivery": expected_delivery_iso,
            },
            idempotency_key,
        )

    async def update_purchase_order_eta(
        self, po_number: str, new_expected_delivery_iso: str, notes: str, idempotency_key: str
    ) -> ERPWriteResult:
        return await self._emit(
            "update_purchase_order_eta",
            {"po_number": po_number, "expected_delivery": new_expected_delivery_iso, "notes": notes},
            idempotency_key,
        )


def _parse_finite_float(raw: Any, default: float, field_name: str, row_idx: int) -> float:
    if raw is None or str(raw).strip() == "":
        return default
    try:
        val = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"Row {row_idx}: {field_name} must be a finite number.")
    if not math.isfinite(val):
        raise ValueError(f"Row {row_idx}: {field_name} must be a finite number (got {raw!r}).")
    return val


def _parse_finite_nonneg_int(raw: Any, default: int, field_name: str, row_idx: int) -> int:
    val = _parse_finite_float(raw, float(default), field_name, row_idx)
    if val < 0:
        raise ValueError(f"Row {row_idx}: {field_name} cannot be negative.")
    return int(round(val))


class StandaloneCSVConnector(BaseERPConnector):
    """Standalone mode for small companies running on Excel/CSV + Leadlock's Postgres/SQLite ledger."""

    name = "standalone_csv"

    def __init__(self) -> None:
        self.recorded_actions: List[Dict[str, Any]] = []

    @staticmethod
    def parse_inventory_csv(csv_text: str) -> List[Dict[str, Any]]:
        """Parse UTF-8 inventory CSV with finite-number validation and optional warehouse column."""
        reader = csv.DictReader(io.StringIO(csv_text.strip()))
        rows: List[Dict[str, Any]] = []
        for idx, row in enumerate(reader, start=2):
            sku = (row.get("sku") or "").strip()
            name = (row.get("name") or "").strip()
            if not sku or not name:
                raise ValueError(f"Row {idx}: sku and name are required.")
            stock = _parse_finite_nonneg_int(row.get("current_stock"), 0, "current_stock", idx)
            unit_cost = _parse_finite_float(row.get("unit_cost"), 10.0, "unit_cost", idx)
            if unit_cost <= 0:
                raise ValueError(f"Row {idx}: unit_cost must be positive.")
            daily_demand = _parse_finite_float(row.get("daily_demand"), 5.0, "daily_demand", idx)
            if daily_demand < 0:
                raise ValueError(f"Row {idx}: daily_demand cannot be negative.")
            reorder_point = _parse_finite_nonneg_int(row.get("reorder_point"), 50, "reorder_point", idx)
            warehouse = (row.get("warehouse") or "").strip() or None
            rows.append({
                "sku": sku,
                "name": name,
                "current_stock": stock,
                "unit_cost": unit_cost,
                "daily_demand": daily_demand,
                "reorder_point": reorder_point,
                "warehouse": warehouse,
            })
        return rows

    async def fetch_open_pos(self) -> List[Dict[str, Any]]:
        return []

    async def fetch_warehouse_balances(self) -> List[Dict[str, Any]]:
        return []

    async def create_warehouse_transfer(
        self, sku: str, source_warehouse: str, dest_warehouse: str, quantity: int, idempotency_key: str
    ) -> ERPWriteResult:
        ref = f"LL-TR-{uuid.uuid4().hex[:6].upper()}"
        payload = {"sku": sku, "source": source_warehouse, "destination": dest_warehouse, "quantity": quantity}
        self.recorded_actions.append({"ref": ref, "op": "transfer", "key": idempotency_key, **payload})
        return ERPWriteResult(True, self.name, "create_warehouse_transfer", idempotency_key, ref, "local://ledger", payload)

    async def create_split_purchase_order(
        self,
        sku: str,
        backup_supplier_id: str,
        quantity: int,
        unit_price: float,
        expected_delivery_iso: str,
        idempotency_key: str,
    ) -> ERPWriteResult:
        ref = f"LL-PO-{uuid.uuid4().hex[:6].upper()}"
        payload = {
            "sku": sku,
            "backup_supplier_id": backup_supplier_id,
            "quantity": quantity,
            "unit_price": unit_price,
            "expected_delivery": expected_delivery_iso,
        }
        self.recorded_actions.append({"ref": ref, "op": "split_po", "key": idempotency_key, **payload})
        return ERPWriteResult(True, self.name, "create_split_purchase_order", idempotency_key, ref, "local://ledger", payload)

    async def update_purchase_order_eta(
        self, po_number: str, new_expected_delivery_iso: str, notes: str, idempotency_key: str
    ) -> ERPWriteResult:
        payload = {"po_number": po_number, "expected_delivery": new_expected_delivery_iso, "notes": notes}
        self.recorded_actions.append({"ref": po_number, "op": "update_eta", "key": idempotency_key, **payload})
        return ERPWriteResult(True, self.name, "update_purchase_order_eta", idempotency_key, po_number, "local://ledger", payload)
