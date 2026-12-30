"""Database-grounded root cause diagnoses, ready-to-send emails, and grounding verifier."""

from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

from config import DB_PATH, SNAPSHOT_NOW, round_usd
from db import get_connection


def _fmt_usd(val: Decimal | float | None) -> str:
    """Format monetary value as $X,XXX.XX."""
    if val is None:
        return "$0.00"
    return f"${round_usd(val):,.2f}"


def generate_top_3_diagnoses(db_path: Path | str = DB_PATH) -> list[dict[str, Any]]:
    """Generate plain-English root cause diagnoses for the Top 3 highest-dollar exceptions."""
    diagnoses: list[dict[str, Any]] = []

    with get_connection(db_path) as conn:
        top_rows = conn.execute(
            """
            SELECT *
            FROM exceptions
            ORDER BY dollar_impact DESC, exception_id ASC
            LIMIT 3;
            """
        ).fetchall()

        for rank, exc in enumerate(top_rows, start=1):
            order_id = exc["order_id"]
            exc_type = exc["exception_type"]
            impact_str = _fmt_usd(exc["dollar_impact"])

            order = conn.execute(
                "SELECT * FROM orders WHERE order_id = ?;", (order_id,)
            ).fetchone()
            events = conn.execute(
                "SELECT * FROM tracking_events WHERE order_id = ? ORDER BY event_timestamp ASC, event_id ASC;",
                (order_id,),
            ).fetchall()

            if exc["invoice_id"]:
                invs = conn.execute(
                    "SELECT * FROM invoices WHERE invoice_id = ?;", (exc["invoice_id"],)
                ).fetchall()
            else:
                invs = conn.execute(
                    "SELECT * FROM invoices WHERE order_id = ? ORDER BY invoice_date ASC, invoice_id ASC;",
                    (order_id,),
                ).fetchall()

            contracted_val = (
                exc["contracted_amount"]
                if exc["contracted_amount"] is not None
                else (order["contracted_rate_usd"] if order else 0.0)
            )
            invoiced_val = (
                exc["invoiced_amount"]
                if exc["invoiced_amount"] is not None
                else (invs[0]["invoiced_usd"] if invs else 0.0)
            )
            inv_id_label = invs[0]["invoice_id"] if invs else "N/A (unbilled)"

            if exc_type == "STALLED_SHIPMENT" and order is not None:
                last_ev = events[-1] if events else None
                last_scan_desc = (
                    f"event {last_ev['event_id']} ({last_ev['status']} at {last_ev['location']}) "
                    f"recorded at {last_ev['event_timestamp']}"
                    if last_ev
                    else f"order creation at {order['order_date']}"
                )
                narrative = (
                    f"Rank #{rank} — {exc['exception_id']} ({exc_type} | Impact: {impact_str}): "
                    f"Enterprise/active order {order_id} for {order['customer_name']} ({order['customer_tier']} tier, "
                    f"order value {_fmt_usd(order['order_value_usd'])}, promised by {order['promised_date']}) "
                    f"shipped via {exc['carrier']} has had zero tracking movement between {last_scan_desc} and "
                    f"reference timestamp {SNAPSHOT_NOW}. Associated freight billing ({inv_id_label}) shows "
                    f"invoiced {_fmt_usd(invoiced_val)} vs contracted {_fmt_usd(contracted_val)}, while operational "
                    f"stalled-shipment exposure puts {impact_str} directly at risk."
                )
            elif exc_type == "BILLING_OVERCHARGE":
                inv_date = invs[0]["invoice_date"] if invs else SNAPSHOT_NOW
                erp_state = order["erp_status"] if order else "Unknown"
                narrative = (
                    f"Rank #{rank} — {exc['exception_id']} ({exc_type} | Impact: {impact_str}): "
                    f"Carrier {exc['carrier']} issued invoice {inv_id_label} on {inv_date} against ERP order "
                    f"{order_id} (ERP status: {erp_state}, order date {order['order_date'] if order else 'N/A'}), "
                    f"billing {_fmt_usd(invoiced_val)} against a contractual entitlement of "
                    f"{_fmt_usd(contracted_val)}. This creates a verified {impact_str} overcharge variance."
                )
            elif exc_type == "SLA_BREACH" and order is not None:
                deliv_evs = [e for e in events if e["status"] == "Delivered"]
                status_clause = (
                    f"was delivered late at {deliv_evs[0]['event_timestamp']} ({deliv_evs[0]['event_id']})"
                    if deliv_evs
                    else f"remains undelivered as of {SNAPSHOT_NOW}"
                )
                narrative = (
                    f"Rank #{rank} — {exc['exception_id']} ({exc_type} | Impact: {impact_str}): "
                    f"{order['customer_tier']} order {order_id} for {order['customer_name']} "
                    f"(order value {_fmt_usd(order['order_value_usd'])}, created {order['order_date']}, "
                    f"promised {order['promised_date']}) shipped via {exc['carrier']} {status_clause}. "
                    f"Freight ledger ({inv_id_label}) reflects invoiced {_fmt_usd(invoiced_val)} vs contracted "
                    f"{_fmt_usd(contracted_val)}, triggering a contractual SLA penalty of {impact_str}."
                )
            else:
                inv_date = invs[0]["invoice_date"] if invs else SNAPSHOT_NOW
                narrative = (
                    f"Rank #{rank} — {exc['exception_id']} ({exc_type} | Impact: {impact_str}): "
                    f"Reconciliation flagged {order_id} with {exc['carrier']} (invoice {inv_id_label} dated "
                    f"{inv_date}; invoiced {_fmt_usd(invoiced_val)} vs contracted {_fmt_usd(contracted_val)}) "
                    f"as of {SNAPSHOT_NOW}, exposing {impact_str}."
                )

            diagnoses.append(
                {
                    "rank": rank,
                    "exception_id": exc["exception_id"],
                    "order_id": order_id,
                    "invoice_id": exc["invoice_id"] or (invs[0]["invoice_id"] if invs else None),
                    "carrier": exc["carrier"],
                    "customer_tier": exc["customer_tier"],
                    "exception_type": exc_type,
                    "dollar_impact": float(round_usd(exc["dollar_impact"])),
                    "contracted_amount": float(round_usd(contracted_val)),
                    "invoiced_amount": float(round_usd(invoiced_val)),
                    "diagnosis": narrative,
                }
            )

    return diagnoses


def generate_carrier_dispute_email(db_path: Path | str = DB_PATH) -> dict[str, Any]:
    """Generate a ready-to-send Carrier Dispute Notice to the highest-overcharge carrier."""
    with get_connection(db_path) as conn:
        top_carrier_row = conn.execute(
            """
            SELECT carrier,
                   COUNT(*) AS cnt,
                   ROUND(SUM(ROUND(dollar_impact * 100)) / 100.0, 2) AS claim_usd
            FROM exceptions
            WHERE exception_type = 'BILLING_OVERCHARGE'
            GROUP BY carrier
            ORDER BY claim_usd DESC, carrier ASC
            LIMIT 1;
            """
        ).fetchone()

        if top_carrier_row is None:
            raise RuntimeError("No BILLING_OVERCHARGE exceptions found in SQLite.")

        carrier = top_carrier_row["carrier"]
        total_claim = round_usd(top_carrier_row["claim_usd"])

        line_rows = conn.execute(
            """
            SELECT e.exception_id,
                   e.order_id,
                   e.invoice_id,
                   e.invoiced_amount,
                   e.contracted_amount,
                   e.dollar_impact,
                   i.invoice_date,
                   o.erp_status
            FROM exceptions e
            JOIN invoices i ON i.invoice_id = e.invoice_id
            LEFT JOIN orders o ON o.order_id = e.order_id
            WHERE e.carrier = ? AND e.exception_type = 'BILLING_OVERCHARGE'
            ORDER BY e.dollar_impact DESC, e.invoice_id ASC;
            """,
            (carrier,),
        ).fetchall()

        lines_text = []
        line_items = []
        for r in line_rows:
            inv_usd = round_usd(r["invoiced_amount"])
            con_usd = round_usd(r["contracted_amount"])
            clm_usd = round_usd(r["dollar_impact"])
            reason_tag = "Cancelled Order Billed" if r["erp_status"] == "Cancelled" else (
                "Duplicate Invoice" if "DUP" in r["exception_id"] else "Rate Card Overcharge (>3%)"
            )
            lines_text.append(
                f"  - Order {r['order_id']} | Invoice {r['invoice_id']} ({r['invoice_date']}): "
                f"Invoiced {_fmt_usd(inv_usd)} vs. Contracted {_fmt_usd(con_usd)} -> "
                f"Disputed Claim: {_fmt_usd(clm_usd)} [{reason_tag}]"
            )
            line_items.append(
                {
                    "order_id": r["order_id"],
                    "invoice_id": r["invoice_id"],
                    "invoice_date": r["invoice_date"],
                    "invoiced_usd": float(inv_usd),
                    "contracted_usd": float(con_usd),
                    "claim_usd": float(clm_usd),
                    "reason": reason_tag,
                }
            )

    carrier_slug = carrier.lower()
    subject = (
        f"FORMAL BILLING DISPUTE — SwiftShip Logistics / {carrier} — "
        f"{len(line_items)} Disputed Invoices Totaling {_fmt_usd(total_claim)}"
    )
    body = "\n".join(
        [
            f"To: Billing & Enterprise Account Audit Team <billing-disputes@{carrier_slug}.example.com>",
            "From: Freight Audit & Finance Operations <freight-audit@swiftship.example.com>",
            f"Date: {SNAPSHOT_NOW}",
            f"Subject: {subject}",
            "",
            f"Dear {carrier} Billing Audit Team,",
            "",
            f"During our automated monthly freight reconciliation cycle as of {SNAPSHOT_NOW}, SwiftShip Logistics "
            f"identified {len(line_items)} invoices exceeding our executed Master Carrier Rate Agreement (beyond the "
            f"contractual 3% rounding tolerance), billing cancelled shipments, or duplicating previously billed orders.",
            "",
            "Disputed Invoice Ledger Summary:",
            *lines_text,
            "",
            f"Total Credit Memo Requested: {_fmt_usd(total_claim)}",
            "",
            "Please issue an itemized credit memo for the disputed total of "
            f"{_fmt_usd(total_claim)} within 10 business days and confirm suspension of auto-debit collection "
            "on the invoice IDs listed above.",
            "",
            "Sincerely,",
            "SwiftShip Logistics — Freight Audit & Reconciliation Team",
        ]
    )

    return {
        "carrier": carrier,
        "recipient": f"billing-disputes@{carrier_slug}.example.com",
        "subject": subject,
        "total_claim_usd": float(total_claim),
        "invoice_count": len(line_items),
        "line_items": line_items,
        "body": body,
    }


def generate_customer_update_email(db_path: Path | str = DB_PATH) -> dict[str, Any]:
    """Generate a proactive Customer Update email for the highest-impact Enterprise shipment issue."""
    with get_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT e.*,
                   o.customer_name,
                   o.customer_email,
                   o.origin,
                   o.destination,
                   o.order_value_usd,
                   o.order_date,
                   o.promised_date
            FROM exceptions e
            JOIN orders o ON o.order_id = e.order_id
            WHERE e.customer_tier = 'Enterprise'
              AND e.exception_type IN ('SLA_BREACH', 'STALLED_SHIPMENT')
            ORDER BY
              CASE WHEN e.exception_type = 'SLA_BREACH' THEN 0 ELSE 1 END ASC,
              e.dollar_impact DESC,
              e.order_id ASC
            LIMIT 1;
            """
        ).fetchone()

        if row is None:
            raise RuntimeError("No impacted Enterprise shipment found in SQLite.")

        order_id = row["order_id"]
        events = conn.execute(
            "SELECT * FROM tracking_events WHERE order_id = ? ORDER BY event_timestamp ASC, event_id ASC;",
            (order_id,),
        ).fetchall()

        all_order_excs = conn.execute(
            "SELECT exception_type, dollar_impact FROM exceptions WHERE order_id = ? ORDER BY exception_id ASC;",
            (order_id,),
        ).fetchall()

    deliv_evs = [e for e in events if e["status"] == "Delivered"]
    latest_ev = events[-1] if events else None

    sla_exc = next((x for x in all_order_excs if x["exception_type"] == "SLA_BREACH"), None)
    sla_credit_usd = round_usd(sla_exc["dollar_impact"]) if sla_exc else round_usd(row["dollar_impact"])

    if deliv_evs:
        actual_status_line = (
            f"Delivered at {deliv_evs[0]['event_timestamp']} ({deliv_evs[0]['location']}, "
            f"scan {deliv_evs[0]['event_id']})"
        )
        next_steps_line = (
            f"1. Automatic SLA Credit: We have pre-approved your contractual 15% Enterprise SLA service credit "
            f"of {_fmt_usd(sla_credit_usd)} (on order value {_fmt_usd(row['order_value_usd'])}), applied directly "
            f"to your current statement.\n"
            f"2. Carrier Corrective Action: {row['carrier']} lane performance from {row['origin']} to "
            f"{row['destination']} has been escalated to executive carrier review."
        )
    else:
        status_labels = {
            "OutForDelivery": "Out for Delivery (Overdue Past Promised SLA)",
            "Delayed": "Delayed in Transit",
            "InTransit": "In Transit",
            "PickedUp": "Picked Up at Origin",
        }
        if latest_ev:
            lead_status = status_labels.get(latest_ev["status"], latest_ev["status"])
            actual_status_line = (
                f"{lead_status} — Latest scan {latest_ev['event_id']} ({latest_ev['status']}) "
                f"at {latest_ev['location']} on {latest_ev['event_timestamp']} (as of {SNAPSHOT_NOW})"
            )
            if latest_ev["status"] == "OutForDelivery":
                action_detail = (
                    f"1. Priority Final-Mile Escalation: Our control tower has dispatched an urgent courier check "
                    f"with {row['carrier']} in {latest_ev['location']} to confirm dock delivery and POD timestamp "
                    f"within 4 hours (with standby expedited replacement staged if unconfirmed)."
                )
            else:
                action_detail = (
                    f"1. Priority Linehaul Escalation: Our control tower has opened an executive tracer with "
                    f"{row['carrier']} to clear the hold at {latest_ev['location']} and confirm dock ETA "
                    f"within 4 hours (with standby expedited replacement staged if unconfirmed)."
                )
        else:
            actual_status_line = f"Awaiting Carrier Scan — Order booked on {row['order_date']} (as of {SNAPSHOT_NOW})"
            action_detail = (
                f"1. Priority Origin Escalation: Our control tower has opened an executive tracer with "
                f"{row['carrier']} at {row['origin']} to confirm pickup and dock ETA within 4 hours."
            )

        next_steps_line = (
            f"{action_detail}\n"
            f"2. Automatic SLA Credit: Your contractual 15% Enterprise SLA credit of {_fmt_usd(sla_credit_usd)} "
            f"(on order value {_fmt_usd(row['order_value_usd'])}) has been automatically credited to your account."
        )

    subject = (
        f"Proactive Enterprise Shipment & SLA Credit Update — Order {order_id} ({row['customer_name']})"
    )
    body = "\n".join(
        [
            f"To: {row['customer_name']} Logistics Team <{row['customer_email']}>",
            "From: Enterprise Control Tower <enterprise-desk@swiftship.example.com>",
            f"Date: {SNAPSHOT_NOW}",
            f"Subject: {subject}",
            "",
            f"Hello {row['customer_name']} Operations Team,",
            "",
            f"We are writing with a proactive status and SLA update regarding your Enterprise shipment {order_id} "
            f"({row['origin']} -> {row['destination']} via {row['carrier']}).",
            "",
            "Shipment Summary:",
            f"  - Order ID: {order_id} (Order Value: {_fmt_usd(row['order_value_usd'])})",
            f"  - Order Date: {row['order_date']}",
            f"  - Promised Delivery SLA: {row['promised_date']}",
            f"  - Current / Actual Status: {actual_status_line}",
            "",
            "Immediate Next Steps & SLA Resolution:",
            next_steps_line,
            "",
            "Your dedicated SwiftShip Enterprise Account Lead is monitoring this order continuously and will send "
            "the next confirmed milestone update promptly.",
            "",
            "Best regards,",
            "SwiftShip Logistics — Enterprise Control Tower",
        ]
    )

    return {
        "order_id": order_id,
        "customer_name": row["customer_name"],
        "recipient": row["customer_email"],
        "carrier": row["carrier"],
        "promised_date": row["promised_date"],
        "sla_credit_usd": float(sla_credit_usd),
        "subject": subject,
        "body": body,
    }


def generate_all_comms(db_path: Path | str = DB_PATH) -> dict[str, Any]:
    """Generate Top 3 root cause diagnoses and both ready-to-send emails."""
    return {
        "top_3_diagnoses": generate_top_3_diagnoses(db_path),
        "carrier_dispute_email": generate_carrier_dispute_email(db_path),
        "customer_update_email": generate_customer_update_email(db_path),
    }


def verify_comms_grounding(db_path: Path | str = DB_PATH, comms_bundle: dict[str, Any] | None = None) -> dict[str, Any]:
    """Parse every Order ID, Invoice ID, Event ID, timestamp, and $ figure from generated comms and verify 100% against SQLite."""
    bundle = comms_bundle if comms_bundle is not None else generate_all_comms(db_path)

    corpus_blocks = [d["diagnosis"] for d in bundle["top_3_diagnoses"]]
    corpus_blocks.append(bundle["carrier_dispute_email"]["subject"])
    corpus_blocks.append(bundle["carrier_dispute_email"]["body"])
    corpus_blocks.append(bundle["customer_update_email"]["subject"])
    corpus_blocks.append(bundle["customer_update_email"]["body"])
    full_text = "\n\n".join(corpus_blocks)

    found_orders = sorted(set(re.findall(r"\bORD-[A-Z0-9-]+\b", full_text)))
    found_invoices = sorted(set(re.findall(r"\bINV-[A-Z0-9-]+\b", full_text)))
    found_events = sorted(set(re.findall(r"\bEVT-[A-Z0-9-]+\b", full_text)))
    found_timestamps = sorted(set(re.findall(r"\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\b", full_text)))
    found_dollars_raw = re.findall(r"\$([0-9]{1,3}(?:,[0-9]{3})*\.[0-9]{2})\b", full_text)

    mismatches: list[str] = []

    with get_connection(db_path) as conn:
        valid_orders: set[str] = set()
        for tbl in ("orders", "tracking_events", "invoices", "exceptions"):
            valid_orders.update(r[0] for r in conn.execute(f"SELECT DISTINCT order_id FROM {tbl};").fetchall())

        valid_invoices: set[str] = set(
            r[0] for r in conn.execute("SELECT DISTINCT invoice_id FROM invoices;").fetchall()
        )
        valid_invoices.update(
            r[0]
            for r in conn.execute("SELECT DISTINCT invoice_id FROM exceptions WHERE invoice_id IS NOT NULL;").fetchall()
        )

        valid_events: set[str] = set(
            r[0] for r in conn.execute("SELECT DISTINCT event_id FROM tracking_events;").fetchall()
        )

        valid_timestamps: set[str] = {SNAPSHOT_NOW}
        valid_timestamps.update(
            r[0] for r in conn.execute("SELECT order_date FROM orders UNION SELECT promised_date FROM orders;").fetchall()
        )
        valid_timestamps.update(
            r[0] for r in conn.execute("SELECT event_timestamp FROM tracking_events;").fetchall()
        )
        valid_timestamps.update(
            r[0] for r in conn.execute("SELECT invoice_date FROM invoices;").fetchall()
        )

        # Build set of valid grounded Decimal dollar figures from SQLite records & carrier overcharge aggregates
        valid_dollar_amounts: set[Decimal] = {Decimal("0.00")}
        for r in conn.execute("SELECT order_value_usd, contracted_rate_usd FROM orders;").fetchall():
            valid_dollar_amounts.add(round_usd(r["order_value_usd"]))
            valid_dollar_amounts.add(round_usd(r["contracted_rate_usd"]))
        for r in conn.execute("SELECT invoiced_usd FROM invoices;").fetchall():
            valid_dollar_amounts.add(round_usd(r["invoiced_usd"]))
        for r in conn.execute(
            "SELECT dollar_impact, contracted_amount, invoiced_amount FROM exceptions;"
        ).fetchall():
            valid_dollar_amounts.add(round_usd(r["dollar_impact"]))
            if r["contracted_amount"] is not None:
                valid_dollar_amounts.add(round_usd(r["contracted_amount"]))
            if r["invoiced_amount"] is not None:
                valid_dollar_amounts.add(round_usd(r["invoiced_amount"]))
        for r in conn.execute(
            """
            SELECT ROUND(SUM(ROUND(dollar_impact * 100)) / 100.0, 2) AS claim_usd
            FROM exceptions
            WHERE exception_type = 'BILLING_OVERCHARGE'
            GROUP BY carrier;
            """
        ).fetchall():
            valid_dollar_amounts.add(round_usd(r["claim_usd"]))

        # Verify every extracted identifier, timestamp, and dollar figure
        for oid in found_orders:
            if oid not in valid_orders:
                mismatches.append(f"Unverified Order ID in text: {oid}")

        for iid in found_invoices:
            if iid not in valid_invoices:
                mismatches.append(f"Unverified Invoice ID in text: {iid}")

        for eid in found_events:
            if eid not in valid_events:
                mismatches.append(f"Unverified Event ID in text: {eid}")

        for ts in found_timestamps:
            if ts not in valid_timestamps:
                mismatches.append(f"Unverified timestamp in text: {ts}")

        checked_dollars: list[str] = []
        for raw_d in found_dollars_raw:
            dec_val = round_usd(raw_d.replace(",", ""))
            checked_dollars.append(f"${dec_val:,.2f}")
            if dec_val not in valid_dollar_amounts:
                mismatches.append(f"Unverified dollar figure in text: ${raw_d}")

        # Cross-verify every dispute email line-item directly against SQLite rows and sum
        dispute = bundle["carrier_dispute_email"]
        line_sum = Decimal("0.00")
        for item in dispute["line_items"]:
            db_row = conn.execute(
                """
                SELECT order_id, invoiced_amount, contracted_amount, dollar_impact
                FROM exceptions
                WHERE carrier = ? AND exception_type = 'BILLING_OVERCHARGE' AND invoice_id = ?;
                """,
                (dispute["carrier"], item["invoice_id"]),
            ).fetchone()
            if db_row is None:
                mismatches.append(f"Dispute line invoice {item['invoice_id']} missing in SQLite exceptions")
                continue
            if db_row["order_id"] != item["order_id"]:
                mismatches.append(f"Order mismatch for {item['invoice_id']}: {item['order_id']} != {db_row['order_id']}")
            if round_usd(db_row["invoiced_amount"]) != round_usd(item["invoiced_usd"]):
                mismatches.append(f"Invoiced mismatch on {item['invoice_id']}")
            if round_usd(db_row["contracted_amount"]) != round_usd(item["contracted_usd"]):
                mismatches.append(f"Contracted mismatch on {item['invoice_id']}")
            if round_usd(db_row["dollar_impact"]) != round_usd(item["claim_usd"]):
                mismatches.append(f"Claim mismatch on {item['invoice_id']}")
            line_sum += round_usd(item["claim_usd"])

        if line_sum != round_usd(dispute["total_claim_usd"]):
            mismatches.append(
                f"Dispute email total claim mismatch: sum={line_sum} vs header={dispute['total_claim_usd']}"
            )

    return {
        "verified": len(mismatches) == 0,
        "checked_order_ids": found_orders,
        "checked_invoice_ids": found_invoices,
        "checked_event_ids": found_events,
        "checked_timestamps": found_timestamps,
        "checked_dollar_figures_count": len(checked_dollars),
        "checked_dollar_figures": sorted(set(checked_dollars)),
        "mismatches": mismatches,
    }


if __name__ == "__main__":
    comms = generate_all_comms()
    verification = verify_comms_grounding(comms_bundle=comms)
    print(json.dumps({"verification": verification, "comms": comms}, indent=2))
