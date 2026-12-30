"""Idempotent data ingestion and quarantine pipeline for SwiftShip Logistics."""

from __future__ import annotations

import csv
import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from config import (
    CARRIERS,
    CURRENCY_SYMBOLS,
    CUSTOMER_TIERS,
    DB_PATH,
    FX_RATES_TO_USD,
    RAW_DATA_DIR,
    SNAPSHOT_NOW,
    ZONE_SURCHARGE_USD,
    compute_contracted_rate_usd,
    round_usd,
)
from db import get_connection, init_db

VALID_EVENT_STATUSES = {"PickedUp", "InTransit", "Delayed", "OutForDelivery", "Delivered"}
VALID_ERP_STATUSES = {"Shipped", "Active", "Fulfilled", "Cancelled"}

DATE_FORMATS = (
    "%Y-%m-%dT%H:%M:%SZ",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%b %d, %Y",
    "%B %d, %Y",
)


def parse_to_iso_utc(raw_value: str, end_of_day_if_date_only: bool = False) -> str:
    """Parse mixed date/timestamp formats to canonical ISO-8601 UTC (YYYY-MM-DDTHH:MM:SSZ)."""
    text = (raw_value or "").strip()
    if not text:
        raise ValueError("Empty date value")

    for fmt in DATE_FORMATS:
        try:
            parsed = datetime.strptime(text, fmt)
            is_date_only = "H" not in fmt
            if is_date_only and end_of_day_if_date_only:
                parsed = parsed.replace(hour=23, minute=59, second=59)
            parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            continue

    # Fallback for ISO strings with explicit numeric offsets
    try:
        iso_candidate = text.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(iso_candidate)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        else:
            parsed = parsed.astimezone(timezone.utc)
        return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise ValueError(f"Unparseable date/timestamp '{text}'") from exc


def parse_currency_to_usd(raw_amount: object, raw_currency: object = "") -> tuple[str, Decimal, Decimal]:
    """Parse mixed currency strings/symbols and convert to exact 2-decimal USD.

    Returns (currency_code, original_amount, usd_amount).
    """
    amt_text = str(raw_amount if raw_amount is not None else "").strip()
    curr_text = str(raw_currency if raw_currency is not None else "").strip().upper()

    if not amt_text:
        raise ValueError("Missing monetary amount")

    detected_symbol_curr = ""
    for sym, code in CURRENCY_SYMBOLS.items():
        if sym in amt_text:
            detected_symbol_curr = code
            amt_text = amt_text.replace(sym, "").strip()
            break

    # Also support inline currency prefix/suffix like "EUR 140.00"
    code_match = re.match(r"^([A-Z]{3})\s+(.+)$", amt_text)
    if code_match:
        detected_symbol_curr = detected_symbol_curr or code_match.group(1)
        amt_text = code_match.group(2).strip()

    currency = detected_symbol_curr or curr_text or "USD"
    if currency not in FX_RATES_TO_USD:
        raise ValueError(f"Unsupported currency code '{currency}'")

    cleaned_number = amt_text.replace(",", "").strip()
    try:
        original_val = Decimal(cleaned_number)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid numeric amount '{raw_amount}'") from exc

    if original_val <= Decimal("0"):
        raise ValueError(f"Non-positive monetary amount '{raw_amount}'")

    original_rounded = round_usd(original_val)
    usd_rounded = round_usd(original_rounded * FX_RATES_TO_USD[currency])
    return currency, original_rounded, usd_rounded


def _quarantine_record(
    conn: sqlite3.Connection,
    source_system: str,
    raw_obj: object,
    error_reason: str,
) -> None:
    """Insert a rejected record into quarantine idempotently using a canonical SHA-256 fingerprint."""
    serialized = json.dumps(raw_obj, sort_keys=True, ensure_ascii=False)
    fingerprint = hashlib.sha256(f"{source_system}::{serialized}".encode("utf-8")).hexdigest()
    conn.execute(
        """
        INSERT OR IGNORE INTO quarantine (
            source_system, record_fingerprint, raw_payload, error_reason, ingested_at
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (source_system, fingerprint, serialized, error_reason, SNAPSHOT_NOW),
    )


def ingest_erp_orders(conn: sqlite3.Connection, csv_path: Path) -> dict[str, int]:
    """Ingest erp_orders.csv idempotently, routing corrupt rows to quarantine."""
    inserted = 0
    ignored_dups = 0
    quarantined = 0

    with csv_path.open("r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            try:
                order_id = (row.get("order_id") or "").strip()
                if not order_id:
                    raise ValueError("Missing required field: order_id")

                carrier = (row.get("carrier") or "").strip()
                if carrier not in CARRIERS:
                    raise ValueError(f"Missing or unrecognized carrier code '{carrier}'")

                tier = (row.get("customer_tier") or "").strip()
                if tier not in CUSTOMER_TIERS:
                    raise ValueError(f"Invalid customer_tier '{tier}'")

                erp_status = (row.get("erp_status") or "").strip()
                if erp_status not in VALID_ERP_STATUSES:
                    raise ValueError(f"Invalid erp_status '{erp_status}'")

                try:
                    zone = int((row.get("zone") or "").strip())
                except ValueError as exc:
                    raise ValueError(f"Invalid shipping zone '{row.get('zone')}'") from exc
                if zone not in ZONE_SURCHARGE_USD:
                    raise ValueError(f"Out-of-range shipping zone '{zone}'")

                try:
                    weight_dec = Decimal((row.get("weight_kg") or "").strip())
                except InvalidOperation as exc:
                    raise ValueError(f"Invalid weight_kg '{row.get('weight_kg')}'") from exc
                if weight_dec <= Decimal("0"):
                    raise ValueError(f"Non-positive weight_kg '{weight_dec}'")

                _, _, order_value_usd = parse_currency_to_usd(row.get("order_value_usd"), "USD")
                order_date_iso = parse_to_iso_utc(row.get("order_date") or "", end_of_day_if_date_only=False)
                promised_date_iso = parse_to_iso_utc(row.get("promised_date") or "", end_of_day_if_date_only=True)
                contracted_usd = compute_contracted_rate_usd(carrier, weight_dec, zone)

                customer_name = (row.get("customer_name") or "").strip() or "Unknown Customer"
                customer_email = (row.get("customer_email") or "").strip() or "unknown@example.com"
                origin = (row.get("origin") or "").strip() or "Unknown Origin"
                destination = (row.get("destination") or "").strip() or "Unknown Destination"

                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO orders (
                        order_id, customer_name, customer_email, customer_tier, carrier,
                        origin, destination, zone, weight_kg, order_value_usd,
                        contracted_rate_usd, order_date, promised_date, erp_status, ingested_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        order_id,
                        customer_name,
                        customer_email,
                        tier,
                        carrier,
                        origin,
                        destination,
                        zone,
                        float(weight_dec),
                        float(order_value_usd),
                        float(contracted_usd),
                        order_date_iso,
                        promised_date_iso,
                        erp_status,
                        SNAPSHOT_NOW,
                    ),
                )
                if cur.rowcount == 1:
                    inserted += 1
                else:
                    ignored_dups += 1

            except ValueError as err:
                _quarantine_record(conn, "erp_orders", row, str(err))
                quarantined += 1

    return {"inserted": inserted, "duplicates_ignored": ignored_dups, "quarantined": quarantined}


def ingest_carrier_webhooks(conn: sqlite3.Connection, json_path: Path) -> dict[str, int]:
    """Ingest carrier_webhooks.json idempotently, routing malformed events to quarantine."""
    inserted = 0
    ignored_dups = 0
    quarantined = 0

    with json_path.open("r", encoding="utf-8") as f:
        payloads = json.load(f)

    for item in payloads:
        try:
            if not isinstance(item, dict):
                raise ValueError("Malformed webhook payload: expected JSON object")

            event_id = str(item.get("event_id") or "").strip()
            if not event_id:
                raise ValueError("Missing required field: event_id")

            order_id = str(item.get("order_id") or "").strip()
            if not order_id:
                raise ValueError("Missing required field: order_id")

            carrier = str(item.get("carrier") or "").strip()
            if carrier not in CARRIERS:
                raise ValueError(f"Missing or unrecognized carrier code '{carrier}'")

            status = str(item.get("status") or "").strip()
            if status not in VALID_EVENT_STATUSES:
                raise ValueError(f"Unrecognized tracking status '{status}'")

            ts_iso = parse_to_iso_utc(str(item.get("timestamp") or ""), end_of_day_if_date_only=False)
            location = str(item.get("location") or "").strip() or "Unknown Location"
            notes = str(item.get("notes") or "").strip()

            cur = conn.execute(
                """
                INSERT OR IGNORE INTO tracking_events (
                    event_id, order_id, carrier, status, event_timestamp, location, notes, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (event_id, order_id, carrier, status, ts_iso, location, notes, SNAPSHOT_NOW),
            )
            if cur.rowcount == 1:
                inserted += 1
            else:
                ignored_dups += 1

        except ValueError as err:
            _quarantine_record(conn, "carrier_webhooks", item, str(err))
            quarantined += 1

    return {"inserted": inserted, "duplicates_ignored": ignored_dups, "quarantined": quarantined}


def ingest_billing_invoices(conn: sqlite3.Connection, json_path: Path) -> dict[str, int]:
    """Ingest billing_invoices.json idempotently, normalizing multi-currency amounts to USD."""
    inserted = 0
    ignored_dups = 0
    quarantined = 0

    with json_path.open("r", encoding="utf-8") as f:
        payloads = json.load(f)

    for item in payloads:
        try:
            if not isinstance(item, dict):
                raise ValueError("Malformed invoice payload: expected JSON object")

            invoice_id = str(item.get("invoice_id") or "").strip()
            if not invoice_id:
                raise ValueError("Missing required field: invoice_id")

            order_id = str(item.get("order_id") or "").strip()
            if not order_id:
                raise ValueError("Missing required field: order_id")

            carrier = str(item.get("carrier") or "").strip()
            if carrier not in CARRIERS:
                raise ValueError(f"Missing or unrecognized carrier code '{carrier}'")

            raw_amt = str(item.get("amount") or "").strip()
            raw_curr = str(item.get("currency") or "").strip()
            orig_curr, orig_amt, usd_amt = parse_currency_to_usd(raw_amt, raw_curr)
            inv_date_iso = parse_to_iso_utc(str(item.get("invoice_date") or ""), end_of_day_if_date_only=False)

            cur = conn.execute(
                """
                INSERT OR IGNORE INTO invoices (
                    invoice_id, order_id, carrier, raw_amount, original_currency,
                    original_amount, invoiced_usd, invoice_date, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    invoice_id,
                    order_id,
                    carrier,
                    raw_amt if not raw_curr else f"{raw_amt} ({raw_curr})",
                    orig_curr,
                    float(orig_amt),
                    float(usd_amt),
                    inv_date_iso,
                    SNAPSHOT_NOW,
                ),
            )
            if cur.rowcount == 1:
                inserted += 1
            else:
                ignored_dups += 1

        except ValueError as err:
            _quarantine_record(conn, "billing_invoices", item, str(err))
            quarantined += 1

    return {"inserted": inserted, "duplicates_ignored": ignored_dups, "quarantined": quarantined}


def run_ingestion(db_path: Path | str = DB_PATH, raw_dir: Path = RAW_DATA_DIR) -> dict[str, dict[str, int]]:
    """Run full idempotent ingestion across ERP orders, carrier webhooks, and billing invoices."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        summary = {
            "erp_orders": ingest_erp_orders(conn, raw_dir / "erp_orders.csv"),
            "carrier_webhooks": ingest_carrier_webhooks(conn, raw_dir / "carrier_webhooks.json"),
            "billing_invoices": ingest_billing_invoices(conn, raw_dir / "billing_invoices.json"),
        }
        conn.commit()
    return summary


if __name__ == "__main__":
    result = run_ingestion()
    print(json.dumps(result, indent=2))
