"""Deterministic synthetic messy dataset generator for SwiftShip Logistics.

Generates raw inputs under data/raw/:
- erp_orders.csv (85 rows: 76 valid unique orders, 5 duplicates, 4 quarantine-bound faults)
- carrier_webhooks.json (250+ events: valid lifecycles, duplicates, out-of-order, orphans, conflicts, malformed)
- billing_invoices.json (89 rows: multi-currency, symbols, <=3% tolerance noise, >3% overcharges, duplicates, cancelled-order bills, orphans, malformed)
"""

from __future__ import annotations

import csv
import json
import random
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from config import (
    CARRIERS,
    FX_RATES_TO_USD,
    RAW_DATA_DIR,
    RANDOM_SEED,
    SNAPSHOT_DT,
    compute_contracted_rate_usd,
    round_usd,
)

ENTERPRISE_CUSTOMERS = [
    ("Northstar MedTech", "ops@northstarmed.example.com"),
    ("Helios Semiconductor", "logistics@heliossemi.example.com"),
    ("Vanguard Aerospace", "supplychain@vanguardaero.example.com"),
    ("Aegis Pharma Group", "freight@aegispharma.example.com"),
    ("Stratos Cloud Hardware", "fulfillment@stratoscloud.example.com"),
    ("Meridian Robotics", "shipping@meridianrobotics.example.com"),
]

STANDARD_CUSTOMERS = [
    ("BlueOak Home Goods", "orders@blueoak.example.com"),
    ("Summit Trail Gear", "warehouse@summittrail.example.com"),
    ("Harborview Apparel", "dispatch@harborview.example.com"),
    ("Cedar & Pine Studio", "hello@cedarpine.example.com"),
    ("Kestrel Bike Co", "parts@kestrelbike.example.com"),
    (" Sunridge Pet Supply", "support@sunridgepet.example.com"),
    ("Copperleaf Roasters", " wholesale@copperleaf.example.com"),
    ("BrightSpark Toys", "shipping@brightspark.example.com"),
]

ORIGINS = ["Chicago, IL", "Dallas, TX", "Newark, NJ", "Atlanta, GA", "Los Angeles, CA", "Columbus, OH"]
DESTINATIONS = ["Boston, MA", "Seattle, WA", "Miami, FL", "Denver, CO", "Phoenix, AZ", "Austin, TX", "Detroit, MI"]
HUB_LOCATIONS = ["Memphis Hub", "Louisville Sort Facility", "Indianapolis Gateway", "Salt Lake Regional", " Newark Port"]


def _format_mixed_date(dt: datetime, style: int) -> str:
    """Format a date in mixed enterprise ERP / invoice styles."""
    mode = style % 4
    if mode == 0:
        return dt.strftime("%Y-%m-%d")
    if mode == 1:
        return dt.strftime("%d/%m/%Y")
    if mode == 2:
        return dt.strftime("%b %d, %Y")
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _format_currency_amount(usd_amount: Decimal, currency: str, use_symbol: bool) -> tuple[str, str]:
    """Convert USD target to foreign currency amount string with mixed symbol/code formatting."""
    fx = FX_RATES_TO_USD[currency]
    local_val = (usd_amount / fx).quantize(Decimal("0.01"))
    symbols = {"USD": "$", "EUR": "€", "GBP": "£", "INR": "₹"}
    if use_symbol:
        if currency == "INR":
            return f"{symbols[currency]}{local_val:,.2f}", ""
        return f"{symbols[currency]}{local_val:.2f}", ""
    return f"{local_val:.2f}", currency


def generate_all_raw_data(output_dir: Path = RAW_DATA_DIR) -> dict[str, int]:
    """Generate deterministic messy CSV and JSON files in data/raw/."""
    rng = random.Random(RANDOM_SEED)
    output_dir.mkdir(parents=True, exist_ok=True)

    erp_rows: list[dict[str, str]] = []
    webhooks: list[object] = []
    invoices: list[object] = []

    # Define deterministic scenario assignments across 76 valid orders (ORD-1001 .. ORD-1076)
    cancelled_indices = {6, 19, 33, 48, 61, 72}          # 6 Cancelled orders
    delivered_late_indices = {2, 9, 15, 24, 37, 44, 53}  # 7 Delivered after promised_date (SLA_BREACH)
    overdue_stalled_indices = {4, 17, 29, 51}            # 4 Undelivered, past promised_date AND >48h stalled (SLA_BREACH + STALLED)
    active_stalled_only_indices = {11, 39, 64}           # 3 Undelivered, promised_date in future, but >48h stalled (STALLED only)
    overdue_recent_scan_indices = {22, 58, 69}           # 3 Undelivered, past promised_date, scanned <24h ago (SLA_BREACH only)
    active_healthy_indices = {14, 31, 46, 67, 74}        # 5 In-transit healthy orders (recent scan, future promised_date)
    conflict_time_indices = {27, 63}                     # 2 Delivered timestamp earlier than PickedUp (ORPHAN_OR_CONFLICT)
    cancelled_but_delivered_indices = {19, 61}           # 2 subset of cancelled_indices that still get Delivered scan

    overcharge_indices = {3, 7, 12, 18, 25, 34, 41, 49, 56, 68}  # 10 invoices > 3% over contracted rate
    tolerance_noise_indices = {5, 16, 28, 42, 55, 70}            # 6 invoices +1.0% to +2.4% (within 3% tolerance)
    duplicate_bill_indices = {10, 38, 59}                        # 3 orders billed twice under distinct invoice_ids
    cancelled_billed_indices = {6, 33, 48}                       # 3 cancelled orders that still received carrier invoices

    event_counter = 5000
    invoice_counter = 2000

    valid_orders_meta: list[dict[str, object]] = []

    for idx in range(1, 77):
        order_id = f"ORD-{1000 + idx}"
        is_enterprise = (idx % 3 == 1) or (idx in {2, 4, 9, 17, 29, 38, 51})
        tier = "Enterprise" if is_enterprise else "Standard"

        if is_enterprise:
            cust_name, cust_email = ENTERPRISE_CUSTOMERS[idx % len(ENTERPRISE_CUSTOMERS)]
            order_value = round_usd(rng.uniform(2800.0, 4900.0))
            weight_kg = round(rng.uniform(35.0, 145.0), 1)
        else:
            cust_name, cust_email = STANDARD_CUSTOMERS[idx % len(STANDARD_CUSTOMERS)]
            order_value = round_usd(rng.uniform(900.0, 2200.0))
            weight_kg = round(rng.uniform(8.0, 65.0), 1)

        # Weight ApexCargo and FastFreight slightly more on overcharges for realistic dispute clustering
        if idx in overcharge_indices:
            carrier = ["ApexCargo", "ApexCargo", "FastFreight", "MetroHaul", "ApexCargo"][idx % 5]
        else:
            carrier = CARRIERS[idx % len(CARRIERS)]

        zone = ((idx - 1) % 4) + 1
        origin = ORIGINS[idx % len(ORIGINS)]
        destination = DESTINATIONS[(idx * 3) % len(DESTINATIONS)]

        # Base order_date in Dec 2026 relative to SNAPSHOT_DT (2026-12-30T12:00:00Z)
        if idx in active_stalled_only_indices:
            order_dt = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)
            promised_dt = datetime(2027, 1, 2, 0, 0, tzinfo=timezone.utc)
        elif idx in active_healthy_indices:
            order_dt = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)
            promised_dt = datetime(2027, 1, 3, 0, 0, tzinfo=timezone.utc)
        elif idx in overdue_stalled_indices:
            order_dt = datetime(2026, 12, 20, 8, 30, tzinfo=timezone.utc)
            promised_dt = datetime(2026, 12, 27, 0, 0, tzinfo=timezone.utc)
        elif idx in overdue_recent_scan_indices:
            order_dt = datetime(2026, 12, 22, 11, 0, tzinfo=timezone.utc)
            promised_dt = datetime(2026, 12, 28, 0, 0, tzinfo=timezone.utc)
        else:
            day_offset = 8 + (idx % 14)  # Dec 8 .. Dec 21
            order_dt = datetime(2026, 12, day_offset, 9, 15, tzinfo=timezone.utc)
            promised_dt = order_dt + timedelta(days=5)

        erp_status = "Cancelled" if idx in cancelled_indices else "Shipped"
        contracted_usd = compute_contracted_rate_usd(carrier, weight_kg, zone)

        erp_row = {
            "order_id": order_id,
            "customer_name": cust_name.strip(),
            "customer_email": cust_email.strip(),
            "customer_tier": tier,
            "carrier": carrier,
            "origin": origin,
            "destination": destination,
            "zone": str(zone),
            "weight_kg": f"{weight_kg:.1f}",
            "order_value_usd": f"{order_value:.2f}",
            "order_date": _format_mixed_date(order_dt, idx),
            "promised_date": _format_mixed_date(promised_dt, idx + 1),
            "erp_status": erp_status,
        }
        erp_rows.append(erp_row)
        valid_orders_meta.append(
            {
                "idx": idx,
                "order_id": order_id,
                "carrier": carrier,
                "tier": tier,
                "zone": zone,
                "weight_kg": weight_kg,
                "order_value": order_value,
                "contracted_usd": contracted_usd,
                "order_dt": order_dt,
                "promised_dt": promised_dt,
                "erp_status": erp_status,
                "origin": origin,
                "destination": destination,
            }
        )

    # Inject 5 intentional duplicate ERP rows (exact re-exports of existing order_ids)
    for dup_source_idx in (1, 13, 26, 45, 62):
        erp_rows.append(dict(erp_rows[dup_source_idx]))

    # Inject 4 corrupted / invalid ERP rows destined for quarantine
    erp_rows.extend(
        [
            {
                "order_id": "ORD-ERR-01",
                "customer_name": "Broken Carrier Corp",
                "customer_email": "ops@brokencarrier.example.com",
                "customer_tier": "Enterprise",
                "carrier": "",  # Missing carrier code
                "origin": "Chicago, IL",
                "destination": "Boston, MA",
                "zone": "2",
                "weight_kg": "42.0",
                "order_value_usd": "3100.00",
                "order_date": "2026-12-15",
                "promised_date": "2026-12-20",
                "erp_status": "Shipped",
            },
            {
                "order_id": "",  # Missing required primary key order_id
                "customer_name": "Ghost Order LLC",
                "customer_email": "ghost@example.com",
                "customer_tier": "Standard",
                "carrier": "FastFreight",
                "origin": "Dallas, TX",
                "destination": "Miami, FL",
                "zone": "3",
                "weight_kg": "19.5",
                "order_value_usd": "1250.00",
                "order_date": "16/12/2026",
                "promised_date": "21/12/2026",
                "erp_status": "Shipped",
            },
            {
                "order_id": "ORD-ERR-03",
                "customer_name": "Bad Date Industries",
                "customer_email": "supply@baddate.example.com",
                "customer_tier": "Enterprise",
                "carrier": "ApexCargo",
                "origin": "Newark, NJ",
                "destination": "Seattle, WA",
                "zone": "4",
                "weight_kg": "88.0",
                "order_value_usd": "4400.00",
                "order_date": "2026-13-45",  # Unparseable date
                "promised_date": "TBD_DATE",
                "erp_status": "Shipped",
            },
            {
                "order_id": "ORD-ERR-04",
                "customer_name": "Corrupt Value Co",
                "customer_email": "ap@corruptval.example.com",
                "customer_tier": "Standard",
                "carrier": "MetroHaul",
                "origin": "Atlanta, GA",
                "destination": "Austin, TX",
                "zone": "2",
                "weight_kg": "-15.0",
                "order_value_usd": "NOT_A_NUMBER",  # Invalid amount & negative weight
                "order_date": "Dec 18, 2026",
                "promised_date": "Dec 23, 2026",
                "erp_status": "Shipped",
            },
        ]
    )

    # Generate tracking events across orders
    for meta in valid_orders_meta:
        idx = int(meta["idx"])
        order_id = str(meta["order_id"])
        carrier = str(meta["carrier"])
        order_dt = meta["order_dt"]
        promised_dt = meta["promised_dt"]
        assert isinstance(order_dt, datetime)
        assert isinstance(promised_dt, datetime)

        # Cancelled orders without conflict have no carrier scans (or just none);
        # cancelled_but_delivered_indices get full contradictory delivery scans!
        if idx in cancelled_indices and idx not in cancelled_but_delivered_indices:
            continue

        pickup_dt = order_dt + timedelta(hours=6)
        order_events: list[dict[str, str]] = []

        def add_ev(status: str, ts: datetime, loc: str, note: str) -> None:
            nonlocal event_counter
            event_counter += 1
            order_events.append(
                {
                    "event_id": f"EVT-{event_counter}",
                    "order_id": order_id,
                    "carrier": carrier,
                    "status": status,
                    "timestamp": ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "location": loc,
                    "notes": note,
                }
            )

        if idx in conflict_time_indices:
            # Contradictory timestamps: Delivered recorded BEFORE PickedUp
            add_ev("PickedUp", pickup_dt + timedelta(hours=30), str(meta["origin"]), "Origin scan recorded late")
            add_ev("InTransit", pickup_dt + timedelta(hours=18), HUB_LOCATIONS[idx % len(HUB_LOCATIONS)], "Hub relay")
            add_ev("Delivered", pickup_dt + timedelta(hours=4), str(meta["destination"]), "POD timestamp clock skew / conflict")
        elif idx in overdue_stalled_indices or idx in active_stalled_only_indices:
            # Active order whose last scan is > 48 hours before SNAPSHOT_NOW (2026-12-30T12:00:00Z)
            add_ev("PickedUp", pickup_dt, str(meta["origin"]), "Shipment collected")
            add_ev("InTransit", pickup_dt + timedelta(hours=14), HUB_LOCATIONS[idx % len(HUB_LOCATIONS)], "Departed regional facility")
            stalled_ts = SNAPSHOT_DT - timedelta(hours=62 + (idx % 35))  # 62h to 96h stalled
            add_ev("Delayed", stalled_ts, HUB_LOCATIONS[(idx + 1) % len(HUB_LOCATIONS)], "Weather / linehaul hold - no subsequent scan")
        elif idx in overdue_recent_scan_indices:
            # Past promised_date, still undelivered, but scanned within last 18 hours (NOT stalled)
            add_ev("PickedUp", pickup_dt, str(meta["origin"]), "Shipment collected")
            add_ev("Delayed", pickup_dt + timedelta(days=2), HUB_LOCATIONS[idx % len(HUB_LOCATIONS)], "Customs / hub backlog")
            recent_ts = SNAPSHOT_DT - timedelta(hours=10 + (idx % 12))
            add_ev("OutForDelivery", recent_ts, str(meta["destination"]), "Out with local courier")
        elif idx in active_healthy_indices:
            # Healthy in-transit order: promised_date in Jan 2027, scanned within last 16 hours
            add_ev("PickedUp", pickup_dt, str(meta["origin"]), "Shipment collected")
            recent_ts = SNAPSHOT_DT - timedelta(hours=8 + (idx % 10))
            add_ev("InTransit", recent_ts, HUB_LOCATIONS[idx % len(HUB_LOCATIONS)], "Arrived at sort facility")
        elif idx in delivered_late_indices:
            # Delivered AFTER promised_date end-of-day (SLA_BREACH)
            add_ev("PickedUp", pickup_dt, str(meta["origin"]), "Shipment collected")
            add_ev("InTransit", pickup_dt + timedelta(days=1, hours=6), HUB_LOCATIONS[idx % len(HUB_LOCATIONS)], "Linehaul transit")
            add_ev("Delayed", pickup_dt + timedelta(days=3), HUB_LOCATIONS[(idx + 2) % len(HUB_LOCATIONS)], "Missed connection")
            late_deliv_dt = promised_dt + timedelta(days=2, hours=14)
            add_ev("OutForDelivery", late_deliv_dt - timedelta(hours=6), str(meta["destination"]), "Out for delivery")
            add_ev("Delivered", late_deliv_dt, str(meta["destination"]), "Signed at dock")
        else:
            # Normal on-time delivery (or cancelled_but_delivered conflict)
            add_ev("PickedUp", pickup_dt, str(meta["origin"]), "Shipment collected")
            add_ev("InTransit", pickup_dt + timedelta(days=1, hours=4), HUB_LOCATIONS[idx % len(HUB_LOCATIONS)], "Processed through hub")
            ontime_deliv_dt = promised_dt - timedelta(days=1, hours=6)
            add_ev("OutForDelivery", ontime_deliv_dt - timedelta(hours=5), str(meta["destination"]), "Out for delivery")
            add_ev("Delivered", ontime_deliv_dt, str(meta["destination"]), "Delivered - front desk")

        # Intentionally shuffle arrival order in raw JSON for every 4th order (out-of-order webhook stream)
        if idx % 4 == 0 and len(order_events) > 2:
            order_events = [order_events[-1], order_events[0], *order_events[1:-1]]

        webhooks.extend(order_events)

    # Add 12 duplicate webhook retries (identical event_id)
    sample_for_dups = [w for w in webhooks[:36:3] if isinstance(w, dict)]
    for dup_ev in sample_for_dups:
        webhooks.append(dict(dup_ev))

    # Add orphan tracking events for 2 order_ids that do not exist in ERP
    for orphan_ord, orphan_carrier in (("ORD-9801", "QuickLine"), ("ORD-9802", "MetroHaul")):
        event_counter += 1
        webhooks.append(
            {
                "event_id": f"EVT-{event_counter}",
                "order_id": orphan_ord,
                "carrier": orphan_carrier,
                "status": "PickedUp",
                "timestamp": "2026-12-21T10:15:00Z",
                "location": "Dallas, TX",
                "notes": "Unmatched label scan",
            }
        )
        event_counter += 1
        webhooks.append(
            {
                "event_id": f"EVT-{event_counter}",
                "order_id": orphan_ord,
                "carrier": orphan_carrier,
                "status": "InTransit",
                "timestamp": "2026-12-22T16:40:00Z",
                "location": "Memphis Hub",
                "notes": "In transit without ERP order match",
            }
        )

    # Add 4 malformed webhook payloads for quarantine
    webhooks.extend(
        [
            {
                "event_id": "",  # Missing event_id
                "order_id": "ORD-1005",
                "carrier": "FastFreight",
                "status": "InTransit",
                "timestamp": "2026-12-20T11:00:00Z",
                "location": "Memphis Hub",
                "notes": "Missing primary event_id",
            },
            {
                "event_id": "EVT-ERR-02",
                "order_id": "",  # Missing order_id
                "carrier": "ApexCargo",
                "status": "Delayed",
                "timestamp": "2026-12-21T14:00:00Z",
                "location": "Louisville Sort Facility",
                "notes": "Blank order reference",
            },
            {
                "event_id": "EVT-ERR-03",
                "order_id": "ORD-1012",
                "carrier": "MetroHaul",
                "status": "InTransit",
                "timestamp": "INVALID-TIMESTAMP-9999",  # Unparseable timestamp
                "location": "Indianapolis Gateway",
                "notes": "Corrupted device clock string",
            },
            "CORRUPTED_RAW_WEBHOOK_FRAME_<<TRUNCATED>>",  # Malformed non-object JSON payload
        ]
    )

    # Generate billing invoices across valid orders
    currencies = ["USD", "USD", "EUR", "GBP", "INR"]
    for meta in valid_orders_meta:
        idx = int(meta["idx"])
        order_id = str(meta["order_id"])
        carrier = str(meta["carrier"])
        contracted_usd = meta["contracted_usd"]
        order_dt = meta["order_dt"]
        assert isinstance(contracted_usd, Decimal)
        assert isinstance(order_dt, datetime)

        # Unbilled cancelled orders (only cancelled_billed_indices receive erroneous bills)
        if idx in cancelled_indices and idx not in cancelled_billed_indices:
            continue

        if idx in overcharge_indices:
            # Significant carrier overcharge (+$260 to +$430 above contracted rate, well beyond 3% tolerance)
            surcharge_bump = Decimal(str(265 + ((idx * 17) % 165)))
            target_usd = round_usd(contracted_usd + surcharge_bump)
        elif idx in tolerance_noise_indices:
            # Minor rounding / FX noise within 3% tolerance (+1.4% to +2.3%) -> should NOT trigger overcharge
            target_usd = round_usd(contracted_usd * Decimal("1.018"))
        elif idx in cancelled_billed_indices:
            # Erroneously billed full freight + restocking surcharge on a Cancelled ERP order
            target_usd = round_usd(contracted_usd + Decimal("240.00"))
        else:
            target_usd = contracted_usd

        currency = currencies[idx % len(currencies)]
        use_symbol = (idx % 2 == 1)
        amt_str, curr_field = _format_currency_amount(target_usd, currency, use_symbol)
        inv_dt = order_dt + timedelta(days=3)

        invoice_counter += 1
        inv_record = {
            "invoice_id": f"INV-{invoice_counter}",
            "order_id": order_id,
            "carrier": carrier,
            "amount": amt_str,
            "currency": curr_field,
            "invoice_date": _format_mixed_date(inv_dt, idx + 2),
        }
        invoices.append(inv_record)

        # Distinct duplicate billing (second distinct invoice_id charging the exact same order again)
        if idx in duplicate_bill_indices:
            invoice_counter += 1
            dup_bill_usd = round_usd(contracted_usd + Decimal("285.00"))
            dup_amt_str, dup_curr_field = _format_currency_amount(dup_bill_usd, "USD", True)
            invoices.append(
                {
                    "invoice_id": f"INV-{invoice_counter}",
                    "order_id": order_id,
                    "carrier": carrier,
                    "amount": dup_amt_str,
                    "currency": dup_curr_field,
                    "invoice_date": _format_mixed_date(inv_dt + timedelta(days=2), idx),
                }
            )

    # Inject 5 exact duplicate invoice payloads (identical invoice_id for ingestion idempotency)
    exact_inv_dups = [inv for inv in invoices[:25:5] if isinstance(inv, dict)]
    for d_inv in exact_inv_dups:
        invoices.append(dict(d_inv))

    # Inject 3 orphan invoices (no matching ERP order_id)
    orphan_invoice_specs = [
        ("ORD-9901", "ApexCargo", Decimal("645.00"), "USD", True, "2026-12-21"),
        ("ORD-9902", "FastFreight", Decimal("540.00"), "EUR", False, "22/12/2026"),
        ("ORD-9903", "QuickLine", Decimal("485.00"), "GBP", True, "Dec 24, 2026"),
    ]
    for orp_ord, orp_car, orp_usd, orp_cur, orp_sym, orp_date in orphan_invoice_specs:
        invoice_counter += 1
        amt_str, curr_field = _format_currency_amount(orp_usd, orp_cur, orp_sym)
        invoices.append(
            {
                "invoice_id": f"INV-{invoice_counter}",
                "order_id": orp_ord,
                "carrier": orp_car,
                "amount": amt_str,
                "currency": curr_field,
                "invoice_date": orp_date,
            }
        )

    # Inject 4 unreadable / malformed invoice records for quarantine
    invoices.extend(
        [
            {
                "invoice_id": "",  # Missing invoice_id
                "order_id": "ORD-1008",
                "carrier": "FastFreight",
                "amount": "$195.00",
                "currency": "USD",
                "invoice_date": "2026-12-19",
            },
            {
                "invoice_id": "INV-ERR-02",
                "order_id": "ORD-1015",
                "carrier": "ApexCargo",
                "amount": "$NaN_CORRUPT",  # Unparseable monetary value
                "currency": "USD",
                "invoice_date": "2026-12-20",
            },
            {
                "invoice_id": "INV-ERR-03",
                "order_id": "ORD-1021",
                "carrier": "MetroHaul",
                "amount": "420.00",
                "currency": "CHF",  # Unsupported currency code
                "invoice_date": "21/12/2026",
            },
            {
                "invoice_id": "INV-ERR-04",
                "order_id": "ORD-1030",
                "carrier": "QuickLine",
                "amount": "-$180.00",  # Negative invoice amount
                "currency": "USD",
                "invoice_date": "2026-12-22",
            },
        ]
    )

    # Write erp_orders.csv
    erp_path = output_dir / "erp_orders.csv"
    fieldnames = [
        "order_id",
        "customer_name",
        "customer_email",
        "customer_tier",
        "carrier",
        "origin",
        "destination",
        "zone",
        "weight_kg",
        "order_value_usd",
        "order_date",
        "promised_date",
        "erp_status",
    ]
    with erp_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(erp_rows)

    # Write carrier_webhooks.json
    webhooks_path = output_dir / "carrier_webhooks.json"
    with webhooks_path.open("w", encoding="utf-8") as f:
        json.dump(webhooks, f, indent=2, ensure_ascii=False)

    # Write billing_invoices.json
    invoices_path = output_dir / "billing_invoices.json"
    with invoices_path.open("w", encoding="utf-8") as f:
        json.dump(invoices, f, indent=2, ensure_ascii=False)

    return {
        "erp_raw_rows": len(erp_rows),
        "webhook_raw_rows": len(webhooks),
        "invoice_raw_rows": len(invoices),
    }


if __name__ == "__main__":
    counts = generate_all_raw_data()
    print(f"Generated raw datasets in {RAW_DATA_DIR}: {counts}")
