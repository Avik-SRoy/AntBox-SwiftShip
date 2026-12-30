"""Deterministic pure Python + SQLite reconciliation engine for SwiftShip Logistics."""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from config import (
    CARRIERS,
    CONFLICT_ADMIN_COST_USD,
    DB_PATH,
    OVERCHARGE_TOLERANCE,
    SLA_PENALTY_RATES,
    SNAPSHOT_DT,
    SNAPSHOT_NOW,
    STALLED_RISK_RATES,
    STALLED_THRESHOLD_HOURS,
    round_usd,
)
from db import get_connection, init_db


def _parse_iso_utc(iso_str: str) -> datetime:
    """Parse canonical YYYY-MM-DDTHH:MM:SSZ timestamp into UTC datetime."""
    return datetime.strptime(iso_str, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _fmt_usd(val: Decimal | float) -> str:
    """Format Decimal or float as $X,XXX.XX."""
    return f"${round_usd(val):,.2f}"


def run_reconciliation(db_path: Path | str = DB_PATH) -> dict[str, Any]:
    """Clear and deterministically recompute all exceptions, returning full verified metrics."""
    init_db(db_path)

    with get_connection(db_path) as conn:
        conn.execute("DELETE FROM exceptions;")

        orders_rows = conn.execute(
            "SELECT * FROM orders ORDER BY order_id ASC;"
        ).fetchall()
        orders_by_id: dict[str, sqlite3.Row] = {r["order_id"]: r for r in orders_rows}

        tracking_rows = conn.execute(
            "SELECT * FROM tracking_events ORDER BY event_timestamp ASC, event_id ASC;"
        ).fetchall()
        events_by_order: dict[str, list[sqlite3.Row]] = defaultdict(list)
        for ev in tracking_rows:
            events_by_order[ev["order_id"]].append(ev)

        invoice_rows = conn.execute(
            "SELECT * FROM invoices ORDER BY invoice_date ASC, invoice_id ASC;"
        ).fetchall()
        invoices_by_order: dict[str, list[sqlite3.Row]] = defaultdict(list)
        for inv in invoice_rows:
            invoices_by_order[inv["order_id"]].append(inv)

        exceptions_to_insert: list[tuple[Any, ...]] = []

        def add_exception(
            *,
            exception_id: str,
            order_id: str,
            invoice_id: str | None,
            carrier: str,
            customer_tier: str,
            exception_type: str,
            severity: str,
            dollar_impact: Decimal,
            contracted_amount: Decimal | None,
            invoiced_amount: Decimal | None,
            details: str,
        ) -> None:
            exceptions_to_insert.append(
                (
                    exception_id,
                    order_id,
                    invoice_id,
                    carrier,
                    customer_tier,
                    exception_type,
                    severity,
                    float(round_usd(dollar_impact)),
                    float(round_usd(contracted_amount)) if contracted_amount is not None else None,
                    float(round_usd(invoiced_amount)) if invoiced_amount is not None else None,
                    details,
                    SNAPSHOT_NOW,
                )
            )

        # ------------------------------------------------------------------
        # 1. Order-level checks: SLA_BREACH, STALLED_SHIPMENT, lifecycle conflicts
        # ------------------------------------------------------------------
        for order_id, order in orders_by_id.items():
            carrier = order["carrier"]
            tier = order["customer_tier"]
            erp_status = order["erp_status"]
            order_val = round_usd(order["order_value_usd"])
            contracted_rate = round_usd(order["contracted_rate_usd"])
            promised_iso = order["promised_date"]
            evs = events_by_order.get(order_id, [])

            delivered_evs = [e for e in evs if e["status"] == "Delivered"]
            pickup_evs = [e for e in evs if e["status"] == "PickedUp"]

            # Check lifecycle conflicts on Cancelled orders
            if erp_status == "Cancelled":
                if delivered_evs:
                    d_ev = delivered_evs[0]
                    add_exception(
                        exception_id=f"EXC-CNF-CAN-{order_id}",
                        order_id=order_id,
                        invoice_id=None,
                        carrier=carrier,
                        customer_tier=tier,
                        exception_type="ORPHAN_OR_CONFLICT",
                        severity="HIGH",
                        dollar_impact=CONFLICT_ADMIN_COST_USD,
                        contracted_amount=Decimal("0.00"),
                        invoiced_amount=None,
                        details=(
                            f"Contradictory lifecycle status on {order_id} ({tier}): ERP status is Cancelled, "
                            f"but {carrier} recorded Delivered scan {d_ev['event_id']} at {d_ev['event_timestamp']}. "
                            f"Assessed {_fmt_usd(CONFLICT_ADMIN_COST_USD)} dispute/audit handling cost."
                        ),
                    )
                continue

            # Check timestamp inversion conflict (Delivered timestamp earlier than PickedUp timestamp)
            has_time_conflict = False
            if delivered_evs and pickup_evs:
                first_deliv = delivered_evs[0]
                first_pickup = pickup_evs[0]
                if first_deliv["event_timestamp"] < first_pickup["event_timestamp"]:
                    has_time_conflict = True
                    add_exception(
                        exception_id=f"EXC-CNF-SEQ-{order_id}",
                        order_id=order_id,
                        invoice_id=None,
                        carrier=carrier,
                        customer_tier=tier,
                        exception_type="ORPHAN_OR_CONFLICT",
                        severity="MEDIUM",
                        dollar_impact=CONFLICT_ADMIN_COST_USD,
                        contracted_amount=contracted_rate,
                        invoiced_amount=None,
                        details=(
                            f"Contradictory tracking sequence on {order_id} ({tier}): Delivered scan "
                            f"{first_deliv['event_id']} ({first_deliv['event_timestamp']}) precedes PickedUp scan "
                            f"{first_pickup['event_id']} ({first_pickup['event_timestamp']}). "
                            f"Assessed {_fmt_usd(CONFLICT_ADMIN_COST_USD)} POD audit cost."
                        ),
                    )

            # 1A. SLA_BREACH check
            penalty_rate = SLA_PENALTY_RATES[tier]
            penalty_pct_label = f"{int(penalty_rate * 100)}%"
            sla_impact = round_usd(order_val * penalty_rate)

            if delivered_evs and not has_time_conflict:
                delivered_iso = delivered_evs[0]["event_timestamp"]
                if delivered_iso > promised_iso:
                    late_hours = (
                        _parse_iso_utc(delivered_iso) - _parse_iso_utc(promised_iso)
                    ).total_seconds() / 3600.0
                    add_exception(
                        exception_id=f"EXC-SLA-{order_id}",
                        order_id=order_id,
                        invoice_id=None,
                        carrier=carrier,
                        customer_tier=tier,
                        exception_type="SLA_BREACH",
                        severity="CRITICAL" if tier == "Enterprise" else "HIGH",
                        dollar_impact=sla_impact,
                        contracted_amount=contracted_rate,
                        invoiced_amount=None,
                        details=(
                            f"[{tier} SLA Breach] Order {order_id} promised by {promised_iso} was delivered "
                            f"late at {delivered_iso} ({late_hours:.1f}h past SLA) via {carrier}. "
                            f"Contractual {penalty_pct_label} penalty on {_fmt_usd(order_val)} order value = "
                            f"{_fmt_usd(sla_impact)}."
                        ),
                    )
            elif not delivered_evs:
                if SNAPSHOT_NOW > promised_iso:
                    overdue_hours = (
                        SNAPSHOT_DT - _parse_iso_utc(promised_iso)
                    ).total_seconds() / 3600.0
                    last_status = evs[-1]["status"] if evs else "NoScan"
                    last_ts = evs[-1]["event_timestamp"] if evs else order["order_date"]
                    add_exception(
                        exception_id=f"EXC-SLA-{order_id}",
                        order_id=order_id,
                        invoice_id=None,
                        carrier=carrier,
                        customer_tier=tier,
                        exception_type="SLA_BREACH",
                        severity="CRITICAL" if tier == "Enterprise" else "HIGH",
                        dollar_impact=sla_impact,
                        contracted_amount=contracted_rate,
                        invoiced_amount=None,
                        details=(
                            f"[{tier} SLA Breach] Order {order_id} promised by {promised_iso} remains undelivered "
                            f"as of {SNAPSHOT_NOW} ({overdue_hours:.1f}h overdue; latest status {last_status} at "
                            f"{last_ts}). Contractual {penalty_pct_label} penalty on {_fmt_usd(order_val)} order "
                            f"value = {_fmt_usd(sla_impact)}."
                        ),
                    )

                # 1B. STALLED_SHIPMENT check (active undelivered orders silent > 48h before SNAPSHOT_NOW)
                latest_ts = evs[-1]["event_timestamp"] if evs else order["order_date"]
                latest_ev_id = evs[-1]["event_id"] if evs else "ERP_CREATED"
                latest_status = evs[-1]["status"] if evs else erp_status
                latest_loc = evs[-1]["location"] if evs else order["origin"]
                hours_silent = (SNAPSHOT_DT - _parse_iso_utc(latest_ts)).total_seconds() / 3600.0

                if hours_silent > STALLED_THRESHOLD_HOURS:
                    risk_rate = STALLED_RISK_RATES[tier]
                    risk_pct_label = f"{int(risk_rate * 100)}%"
                    stalled_impact = round_usd(order_val * risk_rate)
                    add_exception(
                        exception_id=f"EXC-STL-{order_id}",
                        order_id=order_id,
                        invoice_id=None,
                        carrier=carrier,
                        customer_tier=tier,
                        exception_type="STALLED_SHIPMENT",
                        severity="CRITICAL" if tier == "Enterprise" else "MEDIUM",
                        dollar_impact=stalled_impact,
                        contracted_amount=contracted_rate,
                        invoiced_amount=None,
                        details=(
                            f"Active {tier} shipment {order_id} via {carrier} stalled for {hours_silent:.1f}h "
                            f"(>{STALLED_THRESHOLD_HOURS}h threshold) as of {SNAPSHOT_NOW}; last scan {latest_ev_id} "
                            f"({latest_status} at {latest_loc}) on {latest_ts}. Estimated {risk_pct_label} re-ship/SLA "
                            f"exposure on {_fmt_usd(order_val)} order value = {_fmt_usd(stalled_impact)}."
                        ),
                    )

        # ------------------------------------------------------------------
        # 2. Orphan tracking records (tracking order_id absent from ERP orders)
        # ------------------------------------------------------------------
        for tracked_order_id in sorted(events_by_order.keys()):
            if tracked_order_id not in orders_by_id:
                orp_evs = events_by_order[tracked_order_id]
                orp_carrier = orp_evs[-1]["carrier"]
                ev_ids_str = ", ".join(e["event_id"] for e in orp_evs)
                latest_ts = orp_evs[-1]["event_timestamp"]
                add_exception(
                    exception_id=f"EXC-ORP-TRK-{tracked_order_id}",
                    order_id=tracked_order_id,
                    invoice_id=None,
                    carrier=orp_carrier,
                    customer_tier="Unknown",
                    exception_type="ORPHAN_OR_CONFLICT",
                    severity="MEDIUM",
                    dollar_impact=CONFLICT_ADMIN_COST_USD,
                    contracted_amount=Decimal("0.00"),
                    invoiced_amount=None,
                    details=(
                        f"Orphan carrier tracking events ({ev_ids_str}; latest at {latest_ts}) from {orp_carrier} "
                        f"reference {tracked_order_id}, which does not exist in ERP orders. "
                        f"Assessed {_fmt_usd(CONFLICT_ADMIN_COST_USD)} investigation/dispute admin cost."
                    ),
                )

        # ------------------------------------------------------------------
        # 3. Invoice reconciliation: BILLING_OVERCHARGE and orphan invoices
        # ------------------------------------------------------------------
        for billed_order_id in sorted(invoices_by_order.keys()):
            order_invs = invoices_by_order[billed_order_id]

            # 3A. Orphan invoice (no matching ERP order_id)
            if billed_order_id not in orders_by_id:
                for inv in order_invs:
                    inv_usd = round_usd(inv["invoiced_usd"])
                    add_exception(
                        exception_id=f"EXC-ORP-INV-{inv['invoice_id']}",
                        order_id=billed_order_id,
                        invoice_id=inv["invoice_id"],
                        carrier=inv["carrier"],
                        customer_tier="Unknown",
                        exception_type="ORPHAN_OR_CONFLICT",
                        severity="HIGH",
                        dollar_impact=inv_usd,
                        contracted_amount=Decimal("0.00"),
                        invoiced_amount=inv_usd,
                        details=(
                            f"Orphan invoice {inv['invoice_id']} ({inv['invoice_date']}) from {inv['carrier']} "
                            f"billed {_fmt_usd(inv_usd)} against non-existent ERP order {billed_order_id} "
                            f"(contracted amount $0.00). Full {_fmt_usd(inv_usd)} flagged for rejection."
                        ),
                    )
                continue

            # 3B. Matched ERP order billing checks
            order = orders_by_id[billed_order_id]
            tier = order["customer_tier"]
            contracted_usd = round_usd(order["contracted_rate_usd"])
            tolerance_ceiling = round_usd(contracted_usd * (Decimal("1.00") + OVERCHARGE_TOLERANCE))

            if order["erp_status"] == "Cancelled":
                for inv in order_invs:
                    inv_usd = round_usd(inv["invoiced_usd"])
                    add_exception(
                        exception_id=f"EXC-BILL-CAN-{inv['invoice_id']}",
                        order_id=billed_order_id,
                        invoice_id=inv["invoice_id"],
                        carrier=inv["carrier"],
                        customer_tier=tier,
                        exception_type="BILLING_OVERCHARGE",
                        severity="HIGH",
                        dollar_impact=inv_usd,
                        contracted_amount=Decimal("0.00"),
                        invoiced_amount=inv_usd,
                        details=(
                            f"Invoice {inv['invoice_id']} ({inv['invoice_date']}) from {inv['carrier']} billed "
                            f"{_fmt_usd(inv_usd)} for Cancelled ERP order {billed_order_id} (contracted rate $0.00). "
                            f"Full {_fmt_usd(inv_usd)} overcharge reclaimable."
                        ),
                    )
                continue

            # Active/Shipped order: check primary invoice against rate card + 3% tolerance, and flag duplicates
            primary_inv = order_invs[0]
            primary_usd = round_usd(primary_inv["invoiced_usd"])
            if primary_usd > tolerance_ceiling:
                overcharge_usd = round_usd(primary_usd - contracted_usd)
                pct_over = ((primary_usd - contracted_usd) / contracted_usd) * Decimal("100")
                add_exception(
                    exception_id=f"EXC-BILL-OVR-{primary_inv['invoice_id']}",
                    order_id=billed_order_id,
                    invoice_id=primary_inv["invoice_id"],
                    carrier=primary_inv["carrier"],
                    customer_tier=tier,
                    exception_type="BILLING_OVERCHARGE",
                    severity="HIGH" if overcharge_usd >= Decimal("300.00") else "MEDIUM",
                    dollar_impact=overcharge_usd,
                    contracted_amount=contracted_usd,
                    invoiced_amount=primary_usd,
                    details=(
                        f"Invoice {primary_inv['invoice_id']} ({primary_inv['invoice_date']}) from "
                        f"{primary_inv['carrier']} for {billed_order_id} billed {_fmt_usd(primary_usd)} vs "
                        f"contracted {_fmt_usd(contracted_usd)} (+{pct_over:.1f}%, exceeding 3% tolerance ceiling "
                        f"{_fmt_usd(tolerance_ceiling)}). Net overcharge = {_fmt_usd(overcharge_usd)}."
                    ),
                )

            for dup_inv in order_invs[1:]:
                dup_usd = round_usd(dup_inv["invoiced_usd"])
                add_exception(
                    exception_id=f"EXC-BILL-DUP-{dup_inv['invoice_id']}",
                    order_id=billed_order_id,
                    invoice_id=dup_inv["invoice_id"],
                    carrier=dup_inv["carrier"],
                    customer_tier=tier,
                    exception_type="BILLING_OVERCHARGE",
                    severity="HIGH",
                    dollar_impact=dup_usd,
                    contracted_amount=Decimal("0.00"),
                    invoiced_amount=dup_usd,
                    details=(
                        f"Duplicate invoice {dup_inv['invoice_id']} ({dup_inv['invoice_date']}) from "
                        f"{dup_inv['carrier']} double-billed {_fmt_usd(dup_usd)} for order {billed_order_id} "
                        f"(already billed on {primary_inv['invoice_id']}; incremental contracted amount $0.00). "
                        f"Full {_fmt_usd(dup_usd)} duplicate charge reclaimable."
                    ),
                )

        conn.executemany(
            """
            INSERT INTO exceptions (
                exception_id, order_id, invoice_id, carrier, customer_tier,
                exception_type, severity, dollar_impact, contracted_amount,
                invoiced_amount, details, detected_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            exceptions_to_insert,
        )
        conn.commit()

    return get_reconciliation_metrics(db_path)


def get_reconciliation_metrics(db_path: Path | str = DB_PATH) -> dict[str, Any]:
    """Query verified KPI metrics, breakdowns, SLA rates, and Top 3 fixes directly from SQLite."""
    with get_connection(db_path) as conn:
        total_cents_row = conn.execute(
            "SELECT COALESCE(SUM(ROUND(dollar_impact * 100)), 0) AS cents, COUNT(*) AS cnt FROM exceptions;"
        ).fetchone()
        total_at_risk = round_usd(Decimal(int(total_cents_row["cents"])) / Decimal("100"))
        total_exceptions = int(total_cents_row["cnt"])

        by_type_rows = conn.execute(
            """
            SELECT exception_type,
                   COUNT(*) AS count,
                   ROUND(SUM(ROUND(dollar_impact * 100)) / 100.0, 2) AS total_usd
            FROM exceptions
            GROUP BY exception_type
            ORDER BY total_usd DESC, exception_type ASC;
            """
        ).fetchall()
        by_exception_type = [
            {
                "exception_type": r["exception_type"],
                "count": int(r["count"]),
                "dollar_impact": float(round_usd(r["total_usd"])),
            }
            for r in by_type_rows
        ]

        by_carrier_rows = conn.execute(
            """
            SELECT carrier,
                   COUNT(*) AS count,
                   ROUND(SUM(ROUND(dollar_impact * 100)) / 100.0, 2) AS total_usd
            FROM exceptions
            GROUP BY carrier
            ORDER BY total_usd DESC, carrier ASC;
            """
        ).fetchall()
        by_carrier = [
            {
                "carrier": r["carrier"],
                "count": int(r["count"]),
                "dollar_impact": float(round_usd(r["total_usd"])),
            }
            for r in by_carrier_rows
        ]

        # SLA Breach Rate (overall active/non-cancelled orders + Enterprise vs Standard split)
        eligible_rows = conn.execute(
            """
            SELECT customer_tier, COUNT(*) AS cnt
            FROM orders
            WHERE erp_status != 'Cancelled'
            GROUP BY customer_tier;
            """
        ).fetchall()
        eligible_by_tier = {r["customer_tier"]: int(r["cnt"]) for r in eligible_rows}
        total_eligible = sum(eligible_by_tier.values())

        breach_rows = conn.execute(
            """
            SELECT customer_tier, COUNT(*) AS cnt
            FROM exceptions
            WHERE exception_type = 'SLA_BREACH'
            GROUP BY customer_tier;
            """
        ).fetchall()
        breaches_by_tier = {r["customer_tier"]: int(r["cnt"]) for r in breach_rows}
        total_breaches = sum(breaches_by_tier.values())

        ent_elig = eligible_by_tier.get("Enterprise", 0)
        ent_breach = breaches_by_tier.get("Enterprise", 0)
        std_elig = eligible_by_tier.get("Standard", 0)
        std_breach = breaches_by_tier.get("Standard", 0)

        sla_metrics = {
            "overall_breaches": total_breaches,
            "overall_eligible": total_eligible,
            "overall_rate_pct": round((total_breaches / total_eligible * 100.0), 2) if total_eligible else 0.0,
            "enterprise_breaches": ent_breach,
            "enterprise_eligible": ent_elig,
            "enterprise_rate_pct": round((ent_breach / ent_elig * 100.0), 2) if ent_elig else 0.0,
            "standard_breaches": std_breach,
            "standard_eligible": std_elig,
            "standard_rate_pct": round((std_breach / std_elig * 100.0), 2) if std_elig else 0.0,
        }

        overcharge_row = conn.execute(
            """
            SELECT COUNT(*) AS cnt,
                   COALESCE(ROUND(SUM(ROUND(dollar_impact * 100)) / 100.0, 2), 0.0) AS total_usd
            FROM exceptions
            WHERE exception_type = 'BILLING_OVERCHARGE';
            """
        ).fetchone()
        total_overcharges_usd = float(round_usd(overcharge_row["total_usd"]))
        overcharge_count = int(overcharge_row["cnt"])

        quarantine_row = conn.execute("SELECT COUNT(*) AS cnt FROM quarantine;").fetchone()
        quarantine_count = int(quarantine_row["cnt"])

        quarantine_by_source_rows = conn.execute(
            "SELECT source_system, COUNT(*) AS cnt FROM quarantine GROUP BY source_system ORDER BY source_system;"
        ).fetchall()
        quarantine_by_source = {r["source_system"]: int(r["cnt"]) for r in quarantine_by_source_rows}

        # Top 3 individual highest-dollar exceptions (exact record-level fixes)
        top_exc_rows = conn.execute(
            """
            SELECT exception_id, order_id, invoice_id, carrier, customer_tier,
                   exception_type, severity, dollar_impact, contracted_amount,
                   invoiced_amount, details
            FROM exceptions
            ORDER BY dollar_impact DESC, exception_id ASC
            LIMIT 3;
            """
        ).fetchall()
        top_3_exceptions = [dict(r) for r in top_exc_rows]

        # Top 3 systemic carrier + exception_type workstream fixes
        top_workstream_rows = conn.execute(
            """
            SELECT carrier,
                   exception_type,
                   COUNT(*) AS exception_count,
                   ROUND(SUM(ROUND(dollar_impact * 100)) / 100.0, 2) AS total_usd
            FROM exceptions
            GROUP BY carrier, exception_type
            ORDER BY total_usd DESC, carrier ASC, exception_type ASC
            LIMIT 3;
            """
        ).fetchall()
        top_3_workstream_fixes = []
        action_verbs = {
            "BILLING_OVERCHARGE": "File Carrier Billing Overcharge & Duplicate Invoice Dispute",
            "STALLED_SHIPMENT": "Trigger Priority Linehaul Recovery & Re-Ship Intervention",
            "SLA_BREACH": "Enforce Contractual Late-Delivery SLA Penalty Recovery",
            "ORPHAN_OR_CONFLICT": "Reject Unmatched Orphan Bills & Audit Lifecycle Conflicts",
        }
        for rank, r in enumerate(top_workstream_rows, start=1):
            top_3_workstream_fixes.append(
                {
                    "rank": rank,
                    "carrier": r["carrier"],
                    "exception_type": r["exception_type"],
                    "action_title": f"{r['carrier']}: {action_verbs.get(r['exception_type'], r['exception_type'])}",
                    "exception_count": int(r["exception_count"]),
                    "dollar_impact": float(round_usd(r["total_usd"])),
                }
            )

        table_counts = {
            table: int(conn.execute(f"SELECT COUNT(*) AS cnt FROM {table};").fetchone()["cnt"])
            for table in ("orders", "tracking_events", "invoices", "quarantine", "exceptions")
        }

    return {
        "snapshot_now": SNAPSHOT_NOW,
        "total_at_risk_usd": float(total_at_risk),
        "total_exceptions": total_exceptions,
        "by_exception_type": by_exception_type,
        "by_carrier": by_carrier,
        "sla_metrics": sla_metrics,
        "overcharges_usd": total_overcharges_usd,
        "overcharge_count": overcharge_count,
        "quarantine_count": quarantine_count,
        "quarantine_by_source": quarantine_by_source,
        "top_3_fixes": top_3_exceptions,
        "top_3_workstream_fixes": top_3_workstream_fixes,
        "table_counts": table_counts,
    }


if __name__ == "__main__":
    metrics = run_reconciliation()
    print(json.dumps(metrics, indent=2))
