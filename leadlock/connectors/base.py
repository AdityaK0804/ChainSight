"""Abstract ERP Connector contract showing exactly how Leadlock sits on top of external ERPs."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class ERPWriteResult:
    ok: bool
    connector: str
    operation: str
    idempotency_key: str
    external_reference_id: Optional[str] = None
    endpoint: str = ""
    payload: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None


class BaseERPConnector(ABC):
    """Unified adapter contract for Zoho Inventory, Odoo, Cin7, SAP webhooks, or Standalone CSV."""

    name: str = "base"

    @abstractmethod
    async def fetch_open_pos(self) -> List[Dict[str, Any]]:
        """Pull open purchase orders from the client's ERP."""

    @abstractmethod
    async def fetch_warehouse_balances(self) -> List[Dict[str, Any]]:
        """Pull current SKU stock per warehouse from the client's ERP."""

    @abstractmethod
    async def create_warehouse_transfer(
        self,
        sku: str,
        source_warehouse: str,
        dest_warehouse: str,
        quantity: int,
        idempotency_key: str,
    ) -> ERPWriteResult:
        """Write a verified inter-warehouse transfer order back to the client's ERP."""

    @abstractmethod
    async def create_split_purchase_order(
        self,
        sku: str,
        backup_supplier_id: str,
        quantity: int,
        unit_price: float,
        expected_delivery_iso: str,
        idempotency_key: str,
    ) -> ERPWriteResult:
        """Create an approved backup split PO in the client's ERP."""

    @abstractmethod
    async def update_purchase_order_eta(
        self,
        po_number: str,
        new_expected_delivery_iso: str,
        notes: str,
        idempotency_key: str,
    ) -> ERPWriteResult:
        """Sync a parsed supplier ETA revision back to the client's ERP."""
