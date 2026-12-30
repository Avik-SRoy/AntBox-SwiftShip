"""Centralized configuration and business rules for SwiftShip Logistics."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
RAW_DATA_DIR = PROJECT_ROOT / "data" / "raw"
DB_PATH = PROJECT_ROOT / "swiftship.db"
VERIFIED_METRICS_PATH = PROJECT_ROOT / "verified_metrics.txt"

# Fixed deterministic reference timestamp across generation, ingestion, and reconciliation
SNAPSHOT_NOW = "2026-12-30T12:00:00Z"
SNAPSHOT_DT = datetime(2026, 12, 30, 12, 0, 0, tzinfo=timezone.utc)

RANDOM_SEED = 42

CARRIERS = ("FastFreight", "ApexCargo", "MetroHaul", "QuickLine")
CUSTOMER_TIERS = ("Enterprise", "Standard")

# Contracted carrier rate card (USD): base fee + per-kg rate + zone surcharge
CARRIER_RATE_CARD: dict[str, dict[str, Decimal]] = {
    "FastFreight": {"base_usd": Decimal("45.00"), "per_kg_usd": Decimal("3.20")},
    "ApexCargo": {"base_usd": Decimal("52.00"), "per_kg_usd": Decimal("3.60")},
    "MetroHaul": {"base_usd": Decimal("38.00"), "per_kg_usd": Decimal("2.75")},
    "QuickLine": {"base_usd": Decimal("41.00"), "per_kg_usd": Decimal("2.95")},
}

ZONE_SURCHARGE_USD: dict[int, Decimal] = {
    1: Decimal("0.00"),
    2: Decimal("14.00"),
    3: Decimal("28.00"),
    4: Decimal("45.00"),
}

# Fixed FX conversion rates to USD (1 unit of currency -> USD)
FX_RATES_TO_USD: dict[str, Decimal] = {
    "USD": Decimal("1.00"),
    "EUR": Decimal("1.08"),
    "GBP": Decimal("1.27"),
    "INR": Decimal("0.012"),
}

CURRENCY_SYMBOLS: dict[str, str] = {
    "$": "USD",
    "€": "EUR",
    "£": "GBP",
    "₹": "INR",
}

# Billing tolerance: invoices up to contracted_usd * (1 + 0.03) are tolerated
OVERCHARGE_TOLERANCE = Decimal("0.03")

# Contractual SLA breach penalty as % of order_value_usd
SLA_PENALTY_RATES: dict[str, Decimal] = {
    "Enterprise": Decimal("0.15"),
    "Standard": Decimal("0.05"),
}

# Stalled shipment threshold and estimated re-ship / SLA risk exposure (% of order_value_usd)
STALLED_THRESHOLD_HOURS = 48
STALLED_RISK_RATES: dict[str, Decimal] = {
    "Enterprise": Decimal("0.25"),
    "Standard": Decimal("0.10"),
}

# Documented admin / dispute handling cost for non-financial orphan or lifecycle conflicts
CONFLICT_ADMIN_COST_USD = Decimal("150.00")


def round_usd(amount: Decimal | float | int | str) -> Decimal:
    """Round any numeric value to exact 2-decimal USD using ROUND_HALF_UP."""
    return Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def compute_contracted_rate_usd(carrier: str, weight_kg: float | Decimal, zone: int) -> Decimal:
    """Compute contractual shipping charge in USD from carrier rate card."""
    if carrier not in CARRIER_RATE_CARD:
        raise ValueError(f"Unknown carrier: {carrier}")
    if zone not in ZONE_SURCHARGE_USD:
        raise ValueError(f"Unknown shipping zone: {zone}")
    card = CARRIER_RATE_CARD[carrier]
    weight = Decimal(str(weight_kg))
    raw_total = card["base_usd"] + (card["per_kg_usd"] * weight) + ZONE_SURCHARGE_USD[zone]
    return round_usd(raw_total)
