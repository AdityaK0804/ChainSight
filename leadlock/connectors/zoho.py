"""Zoho Inventory REST API v1 Connector (+ Local Sandbox Mock Transport for Testing).

Exact Zoho Inventory endpoints used:
    - GET  /inventory/v1/purchaseorders?status=open
    - GET  /inventory/v1/items
    - POST /inventory/v1/transferorders  (requires from_warehouse_id, to_warehouse_id, line_items[].item_id)
    - POST /inventory/v1/purchaseorders  (requires vendor_id, line_items[].item_id)
    - PUT  /inventory/v1/purchaseorders/{purchaseorder_id}
    - POST {accounts_url}/oauth/v2/token (OAuth2 access-token refresh)
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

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
                "vendor_id": "zoho-vendor-sup-sz",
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
                "item_id": "zoho-item-dsp-042",
                "sku": "DSP-042",
                "name": "OLED Display Module 6.1",
                "warehouses": [
                    {
                        "warehouse_id": "zoho-wh-chennai",
                        "warehouse_name": "WH-A-Chennai",
                        "warehouse_stock_on_hand": 45,
                    },
                    {
                        "warehouse_id": "zoho-wh-pune",
                        "warehouse_name": "WH-B-Pune",
                        "warehouse_stock_on_hand": 65,
                    },
                ],
            }
        ]
        self.transfer_orders: List[Dict[str, Any]] = []
        self.seen_idempotency_keys: Dict[str, Dict[str, Any]] = {}
        self.request_log: List[Dict[str, Any]] = []
        self.refresh_count: int = 0
        self.require_refreshed_token: Optional[str] = None

    def _find_warehouse(self, warehouses: List[Dict[str, Any]], wh_ref: str) -> Optional[Dict[str, Any]]:
        if not wh_ref:
            return None
        for w in warehouses:
            if w.get("warehouse_id") == wh_ref or w.get("warehouse_name") == wh_ref:
                return w
        return None

    def _apply_mock_transfer(self, body: Dict[str, Any]) -> None:
        src = str(body.get("from_warehouse_id") or body.get("from_warehouse_name") or "")
        dst = str(body.get("to_warehouse_id") or body.get("to_warehouse_name") or "")
        for li in body.get("line_items") or []:
            item_id = str(li.get("item_id") or "")
            sku = str(li.get("sku") or "")
            qty = int(li.get("quantity_transfer") or 0)
            if (not item_id and not sku) or qty <= 0:
                continue
            item = next(
                (
                    it
                    for it in self.items
                    if (item_id and it.get("item_id") == item_id) or (sku and it.get("sku") == sku)
                ),
                None,
            )
            if item is None:
                continue
            warehouses = item.setdefault("warehouses", [])
            src_wh = self._find_warehouse(warehouses, src)
            dst_wh = self._find_warehouse(warehouses, dst)
            if src_wh is not None:
                src_wh["warehouse_stock_on_hand"] = max(0, int(src_wh.get("warehouse_stock_on_hand", 0)) - qty)
            if dst_wh is not None:
                dst_wh["warehouse_stock_on_hand"] = int(dst_wh.get("warehouse_stock_on_hand", 0)) + qty
            elif dst:
                warehouses.append({"warehouse_id": dst, "warehouse_name": dst, "warehouse_stock_on_hand": qty})

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method

        # Mock OAuth2 token refresh endpoint
        if method == "POST" and path.endswith("/oauth/v2/token"):
            self.refresh_count += 1
            new_token = f"zoho-refreshed-token-{self.refresh_count}"
            self.require_refreshed_token = new_token
            return httpx.Response(
                200,
                json={"access_token": new_token, "expires_in": 3600, "token_type": "Bearer"},
            )

        if self.require_refreshed_token is not None:
            auth_hdr = request.headers.get("Authorization", "")
            if auth_hdr != f"Zoho-oauthtoken {self.require_refreshed_token}":
                return httpx.Response(401, json={"code": 57, "message": "Invalid OAuth token (expired)."})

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
    """Async Zoho Inventory REST API v1 connector with Zoho ID resolution and OAuth2 token refresh."""

    name = "zoho_inventory"

    def __init__(
        self,
        organization_id: str = "demo-org",
        access_token: str = "sandbox-token",
        base_url: str = "https://www.zohoapis.in/inventory/v1",
        transport: Optional[httpx.AsyncBaseTransport] = None,
        tenant_id: Optional[str] = None,
        refresh_token: str = "",
        client_id: str = "",
        client_secret: str = "",
        accounts_url: str = "https://accounts.zoho.in",
        token_expires_at: Optional[datetime] = None,
        item_id_map: Optional[Dict[str, str]] = None,
        warehouse_id_map: Optional[Dict[str, str]] = None,
        vendor_id_map: Optional[Dict[str, str]] = None,
        on_token_refreshed: Optional[Callable[[str, datetime], None]] = None,
    ) -> None:
        self.organization_id = organization_id
        self.tenant_namespace = (tenant_id or organization_id).strip() or "default"
        self.access_token = access_token
        self.base_url = base_url.rstrip("/")
        self.transport = transport
        self.refresh_token = (refresh_token or "").strip()
        self.client_id = (client_id or "").strip()
        self.client_secret = (client_secret or "").strip()
        self.accounts_url = (accounts_url or "https://accounts.zoho.in").rstrip("/")
        self.token_expires_at = token_expires_at
        self.item_id_map: Dict[str, str] = dict(item_id_map or {})
        self.warehouse_id_map: Dict[str, str] = dict(warehouse_id_map or {})
        self.vendor_id_map: Dict[str, str] = dict(vendor_id_map or {})
        self.on_token_refreshed = on_token_refreshed
        self._catalog_hydrated = False

    def _can_refresh_oauth(self) -> bool:
        return bool(self.refresh_token and self.client_id and self.client_secret)

    def _is_token_expiring(self) -> bool:
        if self.token_expires_at is None:
            return False
        exp = self.token_expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) >= (exp - timedelta(seconds=60))

    async def refresh_access_token(self) -> str:
        """Exchange Zoho refresh_token for a fresh OAuth2 access token."""
        if not self._can_refresh_oauth():
            raise RuntimeError(
                "Zoho OAuth token expired and refresh credentials (zoho_refresh_token, zoho_client_id, zoho_client_secret) are missing."
            )
        token_url = f"{self.accounts_url}/oauth/v2/token"
        params = {
            "refresh_token": self.refresh_token,
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "grant_type": "refresh_token",
        }
        async with httpx.AsyncClient(transport=self.transport, timeout=10.0) as client:
            res = await client.post(token_url, params=params)
            res.raise_for_status()
            data = res.json()
        new_token = str(data.get("access_token") or "").strip()
        if not new_token:
            raise RuntimeError(f"Zoho OAuth refresh failed: {data.get('error', 'missing access_token')}")
        expires_in = int(data.get("expires_in", 3600))
        new_exp = datetime.now(timezone.utc) + timedelta(seconds=max(60, expires_in))
        self.access_token = new_token
        self.token_expires_at = new_exp
        if self.on_token_refreshed is not None:
            self.on_token_refreshed(new_token, new_exp)
        return new_token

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

    async def _request_with_refresh(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> httpx.Response:
        if self._is_token_expiring() and self._can_refresh_oauth():
            await self.refresh_access_token()
        async with self._client(extra_headers) as client:
            res = await client.request(method, path, params=params, json=json_body)
        if res.status_code == 401 and self._can_refresh_oauth():
            await self.refresh_access_token()
            async with self._client(extra_headers) as client:
                res = await client.request(method, path, params=params, json=json_body)
        return res

    async def _hydrate_id_maps_if_needed(self) -> None:
        if self._catalog_hydrated:
            return
        self._catalog_hydrated = True
        try:
            items = await self.fetch_warehouse_balances()
        except Exception:
            return
        for it in items:
            sku = str(it.get("sku") or "").strip()
            item_id = str(it.get("item_id") or "").strip()
            if sku and item_id and sku not in self.item_id_map:
                self.item_id_map[sku] = item_id
            for wh in it.get("warehouses") or []:
                wh_name = str(wh.get("warehouse_name") or "").strip()
                wh_id = str(wh.get("warehouse_id") or "").strip()
                if wh_name and wh_id and wh_name not in self.warehouse_id_map:
                    self.warehouse_id_map[wh_name] = wh_id

    async def _resolve_transfer_ids(
        self, sku: str, source_warehouse: str, dest_warehouse: str
    ) -> Tuple[Optional[str], Optional[str], Optional[str]]:
        if (
            sku not in self.item_id_map
            or source_warehouse not in self.warehouse_id_map
            or dest_warehouse not in self.warehouse_id_map
        ):
            await self._hydrate_id_maps_if_needed()
        return (
            self.item_id_map.get(sku),
            self.warehouse_id_map.get(source_warehouse),
            self.warehouse_id_map.get(dest_warehouse),
        )

    async def fetch_open_pos(self) -> List[Dict[str, Any]]:
        res = await self._request_with_refresh(
            "GET", "/purchaseorders", params={"organization_id": self.organization_id, "status": "open"}
        )
        res.raise_for_status()
        return res.json().get("purchaseorders", [])

    async def fetch_warehouse_balances(self) -> List[Dict[str, Any]]:
        res = await self._request_with_refresh(
            "GET", "/items", params={"organization_id": self.organization_id}
        )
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
        item_id, from_wh_id, to_wh_id = await self._resolve_transfer_ids(sku, source_warehouse, dest_warehouse)
        is_live = self.transport is None
        if is_live and (not item_id or not from_wh_id or not to_wh_id):
            missing = []
            if not item_id:
                missing.append(f"item_id for SKU '{sku}'")
            if not from_wh_id:
                missing.append(f"warehouse_id for '{source_warehouse}'")
            if not to_wh_id:
                missing.append(f"warehouse_id for '{dest_warehouse}'")
            return ERPWriteResult(
                ok=False,
                connector=self.name,
                operation="create_warehouse_transfer",
                idempotency_key=scoped_key,
                external_reference_id=None,
                endpoint=f"POST {self.base_url}/transferorders",
                payload={},
                error=(
                    "Live Zoho transfer order requires Zoho IDs (missing: "
                    + ", ".join(missing)
                    + "). Configure zoho_item_id_map and zoho_warehouse_id_map."
                ),
            )

        payload: Dict[str, Any] = {
            "from_warehouse_id": from_wh_id or source_warehouse,
            "to_warehouse_id": to_wh_id or dest_warehouse,
            "line_items": [
                {
                    "item_id": item_id or sku,
                    "quantity_transfer": quantity,
                }
            ],
        }
        res = await self._request_with_refresh(
            "POST",
            "/transferorders",
            params={"organization_id": self.organization_id},
            json_body=payload,
            extra_headers={"X-Idempotency-Key": scoped_key},
        )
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
        if sku not in self.item_id_map:
            await self._hydrate_id_maps_if_needed()
        item_id = self.item_id_map.get(sku)
        vendor_id = self.vendor_id_map.get(backup_supplier_id)
        is_live = self.transport is None
        if is_live and (not item_id or not vendor_id):
            missing = []
            if not item_id:
                missing.append(f"item_id for SKU '{sku}'")
            if not vendor_id:
                missing.append(f"vendor_id for supplier '{backup_supplier_id}'")
            return ERPWriteResult(
                ok=False,
                connector=self.name,
                operation="create_split_purchase_order",
                idempotency_key=scoped_key,
                external_reference_id=None,
                endpoint=f"POST {self.base_url}/purchaseorders",
                payload={},
                error=(
                    "Live Zoho purchase order requires Zoho IDs (missing: "
                    + ", ".join(missing)
                    + "). Configure zoho_item_id_map and zoho_vendor_id_map."
                ),
            )

        payload = {
            "vendor_id": vendor_id or backup_supplier_id,
            "delivery_date": expected_delivery_iso,
            "line_items": [{"item_id": item_id or sku, "quantity": quantity, "rate": unit_price}],
        }
        res = await self._request_with_refresh(
            "POST",
            "/purchaseorders",
            params={"organization_id": self.organization_id},
            json_body=payload,
            extra_headers={"X-Idempotency-Key": scoped_key},
        )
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
        res = await self._request_with_refresh(
            "PUT",
            f"/purchaseorders/{po_number}",
            params={"organization_id": self.organization_id},
            json_body=payload,
            extra_headers={"X-Idempotency-Key": scoped_key},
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
