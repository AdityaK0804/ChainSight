"""Zoho Inventory REST API v1 Connector (+ Local Sandbox Mock Transport for Testing).

Exact Zoho Inventory endpoints used:
    - GET  /inventory/v1/purchaseorders?status=open
    - GET  /inventory/v1/items
    - POST /inventory/v1/transferorders
    - POST /inventory/v1/purchaseorders
    - PUT  /inventory/v1/purchaseorders/{po_number}
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict, List, Optional

import httpx

from .base import BaseERPConnector, ERPWriteResult


class ZohoSandboxMockTransport(httpx.AsyncBaseTransport):
    """Per-tenant in-memory mock of Zoho Inventory REST API v1 for offline integration tests."""

    def __init__(self, tenant_id: str = "default") -> None:
        self.tenant_id = tenant_id
        self.purchase_orders: List[Dict[str, Any]] = [
            {
                "purchaseorder_id": "zoho-po-891",
                "purchaseorder_number": "PO-2026-0891",
                "vendor_id": "sup-shenzhen",
                "vendor_name": "Shenzhen Electronics Co.",
                "sku": "DSP-042",
                "quantity": 100,
                "unit_price": 28.50,
                "delivery_date": "2026-12-30",
                "status": "open",
            }
        ]
        self.items: List[Dict[str, Any]] = [
            {
                "sku": "DSP-042",
                "name": "OLED Display Module 6.1",
                "warehouses": [
                    {"warehouse_name": "WH-A-Chennai", "warehouse_stock_on_hand": 45},
                    {"warehouse_name": "WH-B-Pune", "warehouse_stock_on_hand": 65},
                ],
            }
        ]
        self.transfer_orders: List[Dict[str, Any]] = []
        self.seen_idempotency_keys: Dict[str, Dict[str, Any]] = {}
        self.request_log: List[Dict[str, Any]] = []

    def _apply_mock_transfer(self, body: Dict[str, Any]) -> None:
        src = str(body.get("from_warehouse_name") or "")
        dst = str(body.get("to_warehouse_name") or "")
        for li in body.get("line_items") or []:
            sku = str(li.get("sku") or "")
            qty = int(li.get("quantity_transfer") or 0)
            if not sku or qty <= 0:
                continue
            item = next((it for it in self.items if it.get("sku") == sku), None)
            if item is None:
                continue
            warehouses = item.setdefault("warehouses", [])
            src_wh = next((w for w in warehouses if w.get("warehouse_name") == src), None)
            dst_wh = next((w for w in warehouses if w.get("warehouse_name") == dst), None)
            if src_wh is not None:
                src_wh["warehouse_stock_on_hand"] = max(0, int(src_wh.get("warehouse_stock_on_hand", 0)) - qty)
            if dst_wh is not None:
                dst_wh["warehouse_stock_on_hand"] = int(dst_wh.get("warehouse_stock_on_hand", 0)) + qty
            elif dst:
                warehouses.append({"warehouse_name": dst, "warehouse_stock_on_hand": qty})

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        org_id = request.url.params.get("organization_id", self.tenant_id)
        idem_key = request.headers.get("X-Idempotency-Key", "").strip()
        cache_key = f"{org_id}:{method}:{path}:{idem_key}" if idem_key else ""
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        self.request_log.append(
            {
                "organization_id": org_id,
                "method": method,
                "path": path,
                "idempotency_key": idem_key,
                "cache_key": cache_key,
                "body": body,
            }
        )

        if cache_key and cache_key in self.seen_idempotency_keys:
            return httpx.Response(200, json=self.seen_idempotency_keys[cache_key])

        if method == "GET" and path.endswith("/purchaseorders"):
            return httpx.Response(200, json={"code": 0, "purchaseorders": self.purchase_orders})

        if method == "GET" and path.endswith("/items"):
            return httpx.Response(200, json={"code": 0, "items": self.items})

        if method == "POST" and path.endswith("/transferorders"):
            ref = f"ZOHO-TO-{uuid.uuid4().hex[:8].upper()}"
            record = {"transfer_order_id": ref, "organization_id": org_id, **body}
            self.transfer_orders.append(record)
            self._apply_mock_transfer(body)
            resp_data = {"code": 0, "transfer_order": record}
            if cache_key:
                self.seen_idempotency_keys[cache_key] = resp_data
            return httpx.Response(201, json=resp_data)

        if method == "POST" and path.endswith("/purchaseorders"):
            ref = f"ZOHO-PO-{uuid.uuid4().hex[:8].upper()}"
            record = {"purchaseorder_id": ref, "organization_id": org_id, **body}
            self.purchase_orders.append(record)
            resp_data = {"code": 0, "purchaseorder": record}
            if cache_key:
                self.seen_idempotency_keys[cache_key] = resp_data
            return httpx.Response(201, json=resp_data)

        if method == "PUT" and "/purchaseorders/" in path:
            po_id = path.rsplit("/", 1)[-1]
            for po in self.purchase_orders:
                if po["purchaseorder_number"] == po_id or po["purchaseorder_id"] == po_id:
                    po["delivery_date"] = body.get("delivery_date", po["delivery_date"])
                    po["notes"] = body.get("notes", "")
            resp_data = {"code": 0, "purchaseorder": {"purchaseorder_id": po_id, **body}}
            if cache_key:
                self.seen_idempotency_keys[cache_key] = resp_data
            return httpx.Response(200, json=resp_data)

        return httpx.Response(404, json={"code": 404, "message": f"Unknown Zoho route {method} {path}"})


class ZohoInventoryConnector(BaseERPConnector):
    """Async Zoho Inventory REST API v1 connector (production + mockable via httpx transport)."""

    name = "zoho_inventory"

    def __init__(
        self,
        organization_id: str = "demo-org",
        access_token: str = "sandbox-token",
        base_url: str = "https://www.zohoapis.in/inventory/v1",
        transport: Optional[httpx.AsyncBaseTransport] = None,
        tenant_id: Optional[str] = None,
    ) -> None:
        self.organization_id = organization_id
        self.tenant_namespace = (tenant_id or organization_id).strip() or "default"
        self.access_token = access_token
        self.base_url = base_url.rstrip("/")
        self.transport = transport

    def _namespaced_key(self, action: str, idempotency_key: str) -> str:
        prefix = f"{self.tenant_namespace}:{action}:"
        if idempotency_key.startswith(prefix):
            return idempotency_key
        if idempotency_key.startswith(f"{self.tenant_namespace}:"):
            return idempotency_key
        return f"{prefix}{idempotency_key}"

    def _client(self, extra_headers: Optional[Dict[str, str]] = None) -> httpx.AsyncClient:
        headers = {
            "Authorization": f"Zoho-oauthtoken {self.access_token}",
            "Content-Type": "application/json",
        }
        if extra_headers:
            headers.update(extra_headers)
        return httpx.AsyncClient(base_url=self.base_url, headers=headers, transport=self.transport, timeout=10.0)

    async def fetch_open_pos(self) -> List[Dict[str, Any]]:
        async with self._client() as client:
            res = await client.get("/purchaseorders", params={"organization_id": self.organization_id, "status": "open"})
            res.raise_for_status()
            return res.json().get("purchaseorders", [])

    async def fetch_warehouse_balances(self) -> List[Dict[str, Any]]:
        async with self._client() as client:
            res = await client.get("/items", params={"organization_id": self.organization_id})
            res.raise_for_status()
            return res.json().get("items", [])

    async def create_warehouse_transfer(
        self,
        sku: str,
        source_warehouse: str,
        dest_warehouse: str,
        quantity: int,
        idempotency_key: str,
    ) -> ERPWriteResult:
        scoped_key = self._namespaced_key("warehouse_transfer", idempotency_key)
        payload = {
            "from_warehouse_name": source_warehouse,
            "to_warehouse_name": dest_warehouse,
            "line_items": [{"sku": sku, "quantity_transfer": quantity}],
        }
        async with self._client({"X-Idempotency-Key": scoped_key}) as client:
            res = await client.post("/transferorders", params={"organization_id": self.organization_id}, json=payload)
            data = res.json()
            ok = res.status_code in (200, 201) and data.get("code") == 0
            return ERPWriteResult(
                ok=ok,
                connector=self.name,
                operation="create_warehouse_transfer",
                idempotency_key=scoped_key,
                external_reference_id=data.get("transfer_order", {}).get("transfer_order_id"),
                endpoint=f"POST {self.base_url}/transferorders",
                payload=payload,
                error=None if ok else data.get("message", f"HTTP {res.status_code}"),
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
        scoped_key = self._namespaced_key("split_po", idempotency_key)
        payload = {
            "vendor_id": backup_supplier_id,
            "delivery_date": expected_delivery_iso,
            "line_items": [{"sku": sku, "quantity": quantity, "rate": unit_price}],
        }
        async with self._client({"X-Idempotency-Key": scoped_key}) as client:
            res = await client.post("/purchaseorders", params={"organization_id": self.organization_id}, json=payload)
            data = res.json()
            ok = res.status_code in (200, 201) and data.get("code") == 0
            return ERPWriteResult(
                ok=ok,
                connector=self.name,
                operation="create_split_purchase_order",
                idempotency_key=scoped_key,
                external_reference_id=data.get("purchaseorder", {}).get("purchaseorder_id"),
                endpoint=f"POST {self.base_url}/purchaseorders",
                payload=payload,
                error=None if ok else data.get("message", f"HTTP {res.status_code}"),
            )

    async def update_purchase_order_eta(
        self,
        po_number: str,
        new_expected_delivery_iso: str,
        notes: str,
        idempotency_key: str,
    ) -> ERPWriteResult:
        scoped_key = self._namespaced_key("update_eta", idempotency_key)
        payload = {"delivery_date": new_expected_delivery_iso, "notes": notes}
        async with self._client({"X-Idempotency-Key": scoped_key}) as client:
            res = await client.put(
                f"/purchaseorders/{po_number}",
                params={"organization_id": self.organization_id},
                json=payload,
            )
            data = res.json()
            ok = res.status_code in (200, 201) and data.get("code") == 0
            return ERPWriteResult(
                ok=ok,
                connector=self.name,
                operation="update_purchase_order_eta",
                idempotency_key=scoped_key,
                external_reference_id=po_number,
                endpoint=f"PUT {self.base_url}/purchaseorders/{po_number}",
                payload=payload,
                error=None if ok else data.get("message", f"HTTP {res.status_code}"),
            )
