"""Supply-Chain Blast-Radius & Concentration Graph.

Plain-English purpose:
    Maps Country/Corridor -> Supplier -> SKU -> Warehouses so that when a supplier
    slips or a regional port gets congested, Leadlock instantly answers:
      - Which SKUs and warehouses are exposed?
      - Which SKUs are 100% single-sourced (HHI = 1.0)?
      - What is the exact daily dollar exposure at risk?
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, List, Sequence


@dataclass
class BlastRadiusReport:
    trigger_type: str  # "supplier" | "country"
    trigger_id: str
    affected_suppliers: List[str]
    affected_skus: List[str]
    single_sourced_skus: List[str]
    affected_warehouses: List[str]
    daily_revenue_at_risk_usd: float
    seven_day_exposure_usd: float
    avg_concentration_hhi: float


class SupplyChainGraph:
    """Lightweight directed dependency graph over Countries, Suppliers, SKUs, and Warehouses."""

    def __init__(self) -> None:
        self.country_to_suppliers: Dict[str, List[str]] = defaultdict(list)
        self.supplier_to_skus: Dict[str, List[str]] = defaultdict(list)
        self.sku_suppliers: Dict[str, List[str]] = defaultdict(list)
        self.sku_meta: Dict[str, Dict] = {}
        self.supplier_meta: Dict[str, Dict] = {}

    @classmethod
    def from_snapshot(cls, suppliers: Sequence[Dict], skus: Sequence[Dict]) -> "SupplyChainGraph":
        g = cls()
        for sup in suppliers:
            sid = str(sup["id"])
            g.supplier_meta[sid] = dict(sup)
            country = str(sup.get("country", "Unknown")).strip()
            g.country_to_suppliers[country.lower()].append(sid)

        for sku in skus:
            code = str(sku["sku"])
            g.sku_meta[code] = dict(sku)
            primary = sku.get("primary_supplier_id")
            if primary is not None:
                psid = str(primary)
                g.supplier_to_skus[psid].append(code)
                g.sku_suppliers[code].append(psid)
            for b in sku.get("backup_suppliers", []):
                bsid = str(b["supplier_id"])
                if bsid not in g.sku_suppliers[code]:
                    g.sku_suppliers[code].append(bsid)
        return g

    def sku_concentration_hhi(self, sku_code: str) -> float:
        """Herfindahl-Hirschman Index: 1.0 = single-sourced bottleneck; lower = diversified."""
        suppliers = self.sku_suppliers.get(sku_code, [])
        n = len(suppliers)
        if n <= 1:
            return 1.0
        # Primary assumed 75% share, backups split remaining 25%
        primary_share = 0.75
        backup_share = 0.25 / (n - 1)
        return round(primary_share**2 + (n - 1) * (backup_share**2), 3)

    def supplier_blast_radius(self, supplier_id: str) -> BlastRadiusReport:
        sid = str(supplier_id)
        return self._compute_radius("supplier", sid, [sid])

    def country_blast_radius(self, country: str) -> BlastRadiusReport:
        sids = self.country_to_suppliers.get(country.strip().lower(), [])
        return self._compute_radius("country", country, sids)

    def _compute_radius(self, trigger_type: str, trigger_id: str, supplier_ids: List[str]) -> BlastRadiusReport:
        affected_skus: List[str] = []
        single_sourced: List[str] = []
        warehouses = set()
        daily_rev = 0.0
        hhis: List[float] = []

        for sid in supplier_ids:
            for code in self.supplier_to_skus.get(sid, []):
                if code in affected_skus:
                    continue
                affected_skus.append(code)
                meta = self.sku_meta[code]
                hhi = self.sku_concentration_hhi(code)
                hhis.append(hhi)
                if hhi >= 0.99:
                    single_sourced.append(code)
                for wh, qty in meta.get("warehouse_balances", {}).items():
                    if qty >= 0:
                        warehouses.add(str(wh))
                # Daily margin/revenue exposure if SKU stocks out
                daily_demand = float(meta.get("daily_demand", 1.0))
                stockout_unit_loss = float(meta.get("stockout_cost_per_unit", float(meta.get("unit_cost", 10.0)) * 2.0))
                daily_rev += daily_demand * stockout_unit_loss

        return BlastRadiusReport(
            trigger_type=trigger_type,
            trigger_id=trigger_id,
            affected_suppliers=sorted(set(supplier_ids)),
            affected_skus=sorted(affected_skus),
            single_sourced_skus=sorted(single_sourced),
            affected_warehouses=sorted(warehouses),
            daily_revenue_at_risk_usd=round(daily_rev, 2),
            seven_day_exposure_usd=round(daily_rev * 7.0, 2),
            avg_concentration_hhi=round(sum(hhis) / len(hhis), 3) if hhis else 0.0,
        )
