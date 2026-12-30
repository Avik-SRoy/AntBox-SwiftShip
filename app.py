"""SwiftShip Logistics — Operations & Freight Audit Reconciliation Dashboard."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.express as px
import streamlit as st

from comms import generate_all_comms, verify_comms_grounding
from config import CARRIERS, DB_PATH, RAW_DATA_DIR, SNAPSHOT_NOW
from db import get_connection, init_db, record_audit_action
from generate_data import generate_all_raw_data
from ingest import run_ingestion
from reconcile import get_reconciliation_metrics, run_reconciliation


def _inject_marble_wallpaper() -> None:
    """Inject a sapphire-blue and obsidian-black veined marble wallpaper and dark glass UI styling."""
    marble_svg = """
    <svg xmlns="http://www.w3.org/2000/svg" width="1200" height="1200" viewBox="0 0 1200 1200">
      <defs>
        <!-- Deep midnight-blue & obsidian cloud swirls -->
        <filter id="marbleSwirl" x="0%" y="0%" width="100%" height="100%">
          <feTurbulence type="fractalNoise" baseFrequency="0.0045 0.0075" numOctaves="5" seed="21" result="baseNoise"/>
          <feTurbulence type="turbulence" baseFrequency="0.009 0.014" numOctaves="4" seed="8" result="warpNoise"/>
          <feDisplacementMap in="baseNoise" in2="warpNoise" scale="140" xChannelSelector="R" yChannelSelector="G" result="warped"/>
          <feColorMatrix in="warped" type="matrix"
            values="0.03 0    0    0 -0.01
                    0.14 0.04 0    0 -0.02
                    0.54 0    0.06 0 -0.05
                    0    0    0    1  0"/>
        </filter>

        <!-- Sharp branching sapphire-cobalt & smoky mineral veins -->
        <filter id="marbleVeins" x="0%" y="0%" width="100%" height="100%">
          <feTurbulence type="turbulence" baseFrequency="0.007 0.016" numOctaves="5" seed="42" result="veinTurb"/>
          <feColorMatrix in="veinTurb" type="luminanceToAlpha" result="veinAlpha"/>
          <feComponentTransfer in="veinAlpha" result="sharpVeins">
            <feFuncA type="table" tableValues="0 0 0 0.55 0.12 0 0 0.35 0 0"/>
          </feComponentTransfer>
          <feFlood flood-color="#1b63c7" flood-opacity="0.65" result="veinColor"/>
          <feComposite in="veinColor" in2="sharpVeins" operator="in"/>
        </filter>

        <!-- Subtle fine secondary azure-ice hairline veins -->
        <filter id="fineVeins" x="0%" y="0%" width="100%" height="100%">
          <feTurbulence type="turbulence" baseFrequency="0.016 0.028" numOctaves="4" seed="77" result="fineTurb"/>
          <feColorMatrix in="fineTurb" type="luminanceToAlpha" result="fineAlpha"/>
          <feComponentTransfer in="fineAlpha" result="hairlines">
            <feFuncA type="table" tableValues="0 0 0 0 0.28 0 0 0 0"/>
          </feComponentTransfer>
          <feFlood flood-color="#56a3ff" flood-opacity="0.32" result="fineColor"/>
          <feComposite in="fineColor" in2="hairlines" operator="in"/>
        </filter>
      </defs>

      <rect width="1200" height="1200" fill="#030509"/>
      <rect width="1200" height="1200" filter="url(#marbleSwirl)" opacity="0.95"/>
      <rect width="1200" height="1200" filter="url(#marbleVeins)"/>
      <rect width="1200" height="1200" filter="url(#fineVeins)"/>
    </svg>
    """.strip()
    b64_svg = base64.b64encode(marble_svg.encode("utf-8")).decode("ascii")

    st.markdown(
        f"""
        <style>
        .stApp {{
            background-color: #03060c;
            background-image:
                radial-gradient(circle at 18% 15%, rgba(20, 74, 158, 0.28) 0%, rgba(4, 7, 13, 0.55) 52%, rgba(2, 4, 8, 0.84) 100%),
                linear-gradient(135deg, rgba(10, 42, 96, 0.25) 0%, rgba(4, 8, 15, 0.65) 55%, rgba(16, 56, 124, 0.22) 100%),
                url("data:image/svg+xml;base64,{b64_svg}");
            background-size: cover, cover, 900px 900px;
            background-attachment: fixed;
            color: #eef4fc;
        }}
        [data-testid="stHeader"] {{
            background: rgba(4, 8, 15, 0.45);
            backdrop-filter: blur(8px);
        }}
        [data-testid="stSidebar"] {{
            background: linear-gradient(180deg, rgba(7, 15, 29, 0.90) 0%, rgba(4, 9, 18, 0.94) 100%);
            border-right: 1px solid rgba(54, 126, 232, 0.28);
            backdrop-filter: blur(12px);
        }}
        [data-testid="stMetric"] {{
            background: rgba(7, 15, 28, 0.76);
            border: 1px solid rgba(60, 134, 240, 0.32);
            border-radius: 10px;
            padding: 14px 16px;
            box-shadow: 0 6px 20px rgba(0, 0, 0, 0.45);
            backdrop-filter: blur(8px);
        }}
        [data-testid="stExpander"], div[data-testid="stDataFrame"] {{
            background: rgba(6, 12, 23, 0.78);
            border-radius: 8px;
        }}
        .stTextArea textarea:disabled {{
            color: #eef4fc !important;
            -webkit-text-fill-color: #eef4fc !important;
            opacity: 1 !important;
            background: rgba(6, 13, 25, 0.88) !important;
            border: 1px solid rgba(60, 134, 240, 0.32) !important;
            font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace !important;
            font-size: 0.86rem !important;
            line-height: 1.45 !important;
        }}
        hr {{
            border-color: rgba(60, 134, 240, 0.28) !important;
        }}
        </style>
        """,
        unsafe_allow_html=True,
    )


def ensure_initialized(db_path: Path = DB_PATH, raw_dir: Path = RAW_DATA_DIR) -> None:
    """Auto-build raw files, SQLite tables, ingestion, and reconciliation on cold boot."""
    required_raw = (
        raw_dir / "erp_orders.csv",
        raw_dir / "carrier_webhooks.json",
        raw_dir / "billing_invoices.json",
    )
    if not all(p.exists() for p in required_raw):
        generate_all_raw_data(raw_dir)

    needs_pipeline = not db_path.exists()
    init_db(db_path)
    if not needs_pipeline:
        with get_connection(db_path) as conn:
            order_cnt = conn.execute("SELECT COUNT(*) FROM orders;").fetchone()[0]
            exc_cnt = conn.execute("SELECT COUNT(*) FROM exceptions;").fetchone()[0]
            if order_cnt == 0 or exc_cnt == 0:
                needs_pipeline = True

    if needs_pipeline:
        run_ingestion(db_path, raw_dir)
        run_reconciliation(db_path)


def load_exceptions_df(db_path: Path = DB_PATH) -> pd.DataFrame:
    """Load all reconciled exceptions joined with their latest audit_log workflow_status."""
    with get_connection(db_path) as conn:
        return pd.read_sql_query(
            """
            SELECT e.exception_id,
                   COALESCE(latest_audit.action, 'OPEN') AS workflow_status,
                   e.order_id,
                   e.invoice_id,
                   e.carrier,
                   e.customer_tier,
                   e.exception_type,
                   e.severity,
                   e.dollar_impact,
                   e.contracted_amount,
                   e.invoiced_amount,
                   e.details,
                   e.detected_at
            FROM exceptions e
            LEFT JOIN (
                SELECT a1.exception_id, a1.action
                FROM audit_log a1
                JOIN (
                    SELECT exception_id, MAX(log_id) AS max_log_id
                    FROM audit_log
                    GROUP BY exception_id
                ) a2 ON a1.log_id = a2.max_log_id
            ) latest_audit ON latest_audit.exception_id = e.exception_id
            ORDER BY e.dollar_impact DESC, e.exception_id ASC;
            """,
            conn,
        )


def load_quarantine_df(db_path: Path = DB_PATH) -> pd.DataFrame:
    """Load all quarantined records from SQLite."""
    with get_connection(db_path) as conn:
        return pd.read_sql_query(
            """
            SELECT id, source_system, error_reason, raw_payload, ingested_at
            FROM quarantine
            ORDER BY id ASC;
            """,
            conn,
        )


def load_audit_log_df(db_path: Path = DB_PATH) -> pd.DataFrame:
    """Load all operator workflow actions from audit_log sorted newest-first."""
    with get_connection(db_path) as conn:
        return pd.read_sql_query(
            """
            SELECT log_id, created_at, exception_id, order_id, action, actor, note
            FROM audit_log
            ORDER BY log_id DESC;
            """,
            conn,
        )


def load_order_inspector_bundle(order_id: str, db_path: Path = DB_PATH) -> dict[str, Any]:
    """Load linked ERP Order, chronological Tracking Timeline, and Invoice Ledger for one order_id."""
    with get_connection(db_path) as conn:
        order_row = conn.execute(
            "SELECT * FROM orders WHERE order_id = ?;", (order_id,)
        ).fetchone()
        tracking_df = pd.read_sql_query(
            """
            SELECT event_timestamp, status, location, event_id, carrier, notes
            FROM tracking_events
            WHERE order_id = ?
            ORDER BY event_timestamp ASC, event_id ASC;
            """,
            conn,
            params=(order_id,),
        )
        invoices_df = pd.read_sql_query(
            """
            SELECT invoice_id,
                   invoiced_usd AS amount_usd,
                   raw_amount,
                   original_currency,
                   carrier,
                   invoice_date
            FROM invoices
            WHERE order_id = ?
            ORDER BY invoice_date ASC, invoice_id ASC;
            """,
            conn,
            params=(order_id,),
        )
    return {
        "order": dict(order_row) if order_row is not None else None,
        "tracking_df": tracking_df,
        "invoices_df": invoices_df,
    }


def render_app() -> None:
    """Render the single-screen SwiftShip Logistics Reconciliation Dashboard."""
    st.set_page_config(
        page_title="SwiftShip Logistics | Freight & SLA Control Tower",
        page_icon="📦",
        layout="wide",
    )
    _inject_marble_wallpaper()

    ensure_initialized()

    flash_msg = st.session_state.pop("audit_flash_msg", None)
    if flash_msg:
        st.toast(flash_msg, icon="✅")

    metrics = get_reconciliation_metrics()
    all_exceptions_df = load_exceptions_df()
    quarantine_df = load_quarantine_df()
    audit_log_df = load_audit_log_df()

    # ------------------------------------------------------------------
    # Sidebar Filters & Controls
    # ------------------------------------------------------------------
    with st.sidebar:
        st.header("Control Tower Filters")
        st.caption(f"Deterministic Snapshot:\n`{SNAPSHOT_NOW}`")

        carrier_options = list(CARRIERS)
        selected_carriers = st.multiselect(
            "Carrier",
            options=carrier_options,
            default=carrier_options,
        )

        tier_options = ["Enterprise", "Standard", "Unknown"]
        selected_tiers = st.multiselect(
            "Customer Tier",
            options=tier_options,
            default=tier_options,
        )

        exc_type_options = [
            "BILLING_OVERCHARGE",
            "SLA_BREACH",
            "STALLED_SHIPMENT",
            "ORPHAN_OR_CONFLICT",
        ]
        selected_types = st.multiselect(
            "Exception Type",
            options=exc_type_options,
            default=exc_type_options,
        )

        st.divider()
        if st.button("Re-run Idempotent Ingestion & Reconcile"):
            run_ingestion()
            run_reconciliation()
            st.session_state["audit_flash_msg"] = (
                "Ingestion & reconciliation completed idempotently (audit_log preserved)."
            )
            st.rerun()

        tbl = metrics["table_counts"]
        st.caption(
            f"**SQLite Ledger (`swiftship.db`)**\n"
            f"- Orders: `{tbl['orders']}`\n"
            f"- Tracking Events: `{tbl['tracking_events']}`\n"
            f"- Invoices: `{tbl['invoices']}`\n"
            f"- Exceptions: `{tbl['exceptions']}`\n"
            f"- Quarantined: `{tbl['quarantine']}`\n"
            f"- Audit Log Actions: `{len(audit_log_df)}`"
        )

    filtered_df = (
        all_exceptions_df[
            all_exceptions_df["carrier"].isin(selected_carriers)
            & all_exceptions_df["customer_tier"].isin(selected_tiers)
            & all_exceptions_df["exception_type"].isin(selected_types)
        ]
        .sort_values(by=["dollar_impact", "exception_id"], ascending=[False, True])
        .copy()
    )

    is_filtered = len(filtered_df) != len(all_exceptions_df)

    # ------------------------------------------------------------------
    # Title & Top KPI Row
    # ------------------------------------------------------------------
    st.title("SwiftShip Logistics — Freight Audit & SLA Reconciliation")
    st.caption(
        f"Deterministic SQLite Control Tower | Reference Clock: `{SNAPSHOT_NOW}` | "
        f"Overcharge Tolerance: `3.0%` | Stalled Threshold: `>48h`"
    )

    if flash_msg:
        st.success(flash_msg)

    sla = metrics["sla_metrics"]
    filtered_risk = float(filtered_df["dollar_impact"].sum()) if not filtered_df.empty else 0.0
    filtered_overcharges = (
        float(filtered_df.loc[filtered_df["exception_type"] == "BILLING_OVERCHARGE", "dollar_impact"].sum())
        if not filtered_df.empty
        else 0.0
    )

    kpi1, kpi2, kpi3, kpi4 = st.columns(4)
    with kpi1:
        st.metric(
            label="Total $ at Risk (Filtered)" if is_filtered else "Total $ at Risk",
            value=f"${filtered_risk:,.2f}" if is_filtered else f"${metrics['total_at_risk_usd']:,.2f}",
            delta=(
                f"Portfolio Total: ${metrics['total_at_risk_usd']:,.2f}"
                if is_filtered
                else f"{metrics['total_exceptions']} Verified Exceptions"
            ),
            delta_color="off",
        )
    with kpi2:
        st.metric(
            label="SLA Breach Rate (Active/Fulfilled)",
            value=f"{sla['overall_rate_pct']:.1f}% ({sla['overall_breaches']}/{sla['overall_eligible']})",
            delta=(
                f"Ent: {sla['enterprise_rate_pct']:.1f}% ({sla['enterprise_breaches']}/{sla['enterprise_eligible']}) | "
                f"Std: {sla['standard_rate_pct']:.1f}% ({sla['standard_breaches']}/{sla['standard_eligible']})"
            ),
            delta_color="off",
        )
    with kpi3:
        st.metric(
            label="Overcharges Found (Filtered)" if is_filtered else "Overcharges Found ($)",
            value=f"${filtered_overcharges:,.2f}" if is_filtered else f"${metrics['overcharges_usd']:,.2f}",
            delta=f"{metrics['overcharge_count']} Disputable Carrier Invoices",
            delta_color="off",
        )
    with kpi4:
        q_src = metrics["quarantine_by_source"]
        st.metric(
            label="Quarantined Records",
            value=f"{metrics['quarantine_count']}",
            delta=(
                f"ERP: {q_src.get('erp_orders', 0)} | "
                f"Webhooks: {q_src.get('carrier_webhooks', 0)} | "
                f"Invoices: {q_src.get('billing_invoices', 0)}"
            ),
            delta_color="off",
        )

    st.divider()

    # ------------------------------------------------------------------
    # Charts & Ranked Top 3 Fixes Row
    # ------------------------------------------------------------------
    chart_col1, chart_col2, fixes_col = st.columns([1.15, 1.15, 1.1])

    with chart_col1:
        st.subheader("Dollar Impact by Exception Type")
        if not filtered_df.empty:
            type_agg = (
                filtered_df.groupby("exception_type", as_index=False)["dollar_impact"]
                .sum()
                .sort_values("dollar_impact", ascending=True)
            )
            fig_type = px.bar(
                type_agg,
                x="dollar_impact",
                y="exception_type",
                orientation="h",
                text=type_agg["dollar_impact"].map(lambda v: f"${v:,.2f}"),
                color="exception_type",
                color_discrete_sequence=["#123d7a", "#1b5cb8", "#2e7cf6", "#6eb0ff"],
            )
            fig_type.update_traces(textposition="outside", cliponaxis=False, textfont_color="#eef4fc")
            fig_type.update_layout(
                showlegend=False,
                height=300,
                margin=dict(l=10, r=70, t=10, b=10),
                xaxis_title="USD Impact ($)",
                yaxis_title=None,
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="rgba(6,13,24,0.45)",
                font=dict(color="#eef4fc"),
                xaxis=dict(gridcolor="rgba(75,145,245,0.16)"),
                yaxis=dict(gridcolor="rgba(75,145,245,0.08)"),
            )
            st.plotly_chart(fig_type, width="stretch")
        else:
            st.info("No exceptions match current filter criteria.")

    with chart_col2:
        st.subheader("Dollar Impact by Carrier")
        if not filtered_df.empty:
            carrier_agg = (
                filtered_df.groupby("carrier", as_index=False)["dollar_impact"]
                .sum()
                .sort_values("dollar_impact", ascending=False)
            )
            fig_carrier = px.bar(
                carrier_agg,
                x="carrier",
                y="dollar_impact",
                text=carrier_agg["dollar_impact"].map(lambda v: f"${v:,.2f}"),
                color="carrier",
                color_discrete_sequence=["#2e7cf6", "#1f62c9", "#154694", "#0d2e63"],
            )
            fig_carrier.update_traces(textposition="outside", cliponaxis=False, textfont_color="#eef4fc")
            fig_carrier.update_layout(
                showlegend=False,
                height=300,
                margin=dict(l=10, r=10, t=25, b=10),
                xaxis_title=None,
                yaxis_title="USD Impact ($)",
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="rgba(6,13,24,0.45)",
                font=dict(color="#eef4fc"),
                xaxis=dict(gridcolor="rgba(75,145,245,0.08)"),
                yaxis=dict(gridcolor="rgba(75,145,245,0.16)"),
            )
            st.plotly_chart(fig_carrier, width="stretch")
        else:
            st.info("No carrier data for current filter selection.")

    with fixes_col:
        st.subheader("Top 3 Fixes Worth the Most Money")
        for fix in metrics["top_3_workstream_fixes"]:
            st.markdown(
                f"**#{fix['rank']} — ${fix['dollar_impact']:,.2f}** "
                f"(`{fix['exception_count']}` records)\n\n"
                f"{fix['action_title']}"
            )
        with st.expander("View Top 3 Single-Order Exceptions"):
            for idx, rec in enumerate(metrics["top_3_fixes"], start=1):
                st.markdown(
                    f"**{idx}. `{rec['order_id']}`** (`{rec['exception_type']}` via `{rec['carrier']}`) — "
                    f"**${rec['dollar_impact']:,.2f}**"
                )

    st.divider()

    # ------------------------------------------------------------------
    # Interactive Exception Inspector (Table + Workflow Actions + 3-Column Trace)
    # ------------------------------------------------------------------
    st.subheader(f"Interactive Exception Inspector ({len(filtered_df)} matching records)")
    st.caption(
        "Sorted by `dollar_impact DESC` by default so the largest leaks appear first. "
        "Click any row (or choose from the quick selector) to inspect records and log workflow actions."
    )

    if filtered_df.empty:
        st.warning("Adjust sidebar filters to view and inspect exceptions.")
    else:
        display_df = (
            filtered_df[
                [
                    "exception_id",
                    "workflow_status",
                    "dollar_impact",
                    "order_id",
                    "invoice_id",
                    "carrier",
                    "customer_tier",
                    "exception_type",
                    "severity",
                    "contracted_amount",
                    "invoiced_amount",
                    "details",
                ]
            ]
            .sort_values(by=["dollar_impact", "exception_id"], ascending=[False, True])
            .reset_index(drop=True)
        )

        selection_event = st.dataframe(
            display_df,
            width="stretch",
            hide_index=True,
            height=270,
            on_select="rerun",
            selection_mode="single-row",
            column_config={
                "workflow_status": st.column_config.TextColumn("Workflow Status"),
                "dollar_impact": st.column_config.NumberColumn("Dollar Impact", format="$%.2f"),
                "contracted_amount": st.column_config.NumberColumn("Contracted ($)", format="$%.2f"),
                "invoiced_amount": st.column_config.NumberColumn("Invoiced ($)", format="$%.2f"),
            },
        )

        selected_row_idx = 0
        if (
            selection_event is not None
            and hasattr(selection_event, "selection")
            and selection_event.selection.rows
        ):
            selected_row_idx = int(selection_event.selection.rows[0])

        option_labels = [
            f"{r['exception_id']} [{r['workflow_status']}] | {r['order_id']} | "
            f"{r['carrier']} | {r['exception_type']} | ${r['dollar_impact']:,.2f}"
            for _, r in display_df.iterrows()
        ]
        chosen_label = st.selectbox(
            "Selected Exception for Deep-Dive Trace:",
            options=option_labels,
            index=selected_row_idx,
        )
        chosen_idx = option_labels.index(chosen_label)
        active_exc = display_df.iloc[chosen_idx]
        active_exc_id = str(active_exc["exception_id"])
        inspected_order_id = str(active_exc["order_id"])
        current_wf_status = str(active_exc["workflow_status"])

        st.info(
            f"**Exception Finding (`{active_exc_id}` | Current Workflow Status: `{current_wf_status}`):** "
            f"{active_exc['details']}"
        )

        # Operator Action Workflow Bar
        wf_status_col, wf_note_col = st.columns([1.0, 2.2])
        with wf_status_col:
            st.markdown(
                f"**Workflow Status:** `{current_wf_status}`\n\n"
                f"Actor: `Ops Manager`"
            )
        with wf_note_col:
            action_note = st.text_input(
                "Optional Workflow Note",
                value="",
                placeholder="Add audit note (e.g., Credit memo ticket #CM-204 opened with carrier)...",
                key=f"wf_note_{active_exc_id}",
            )

        btn_col1, btn_col2, btn_col3 = st.columns(3)
        with btn_col1:
            if st.button("Approve Dispute", key=f"btn_approve_{active_exc_id}", width="stretch"):
                record_audit_action(
                    exception_id=active_exc_id,
                    order_id=inspected_order_id,
                    action="APPROVED_DISPUTE",
                    actor="Ops Manager",
                    note=action_note,
                )
                st.session_state["audit_flash_msg"] = (
                    f"Recorded APPROVED_DISPUTE for {active_exc_id} ({inspected_order_id})."
                )
                st.rerun()
        with btn_col2:
            if st.button("Mark Resolved", key=f"btn_resolve_{active_exc_id}", width="stretch"):
                record_audit_action(
                    exception_id=active_exc_id,
                    order_id=inspected_order_id,
                    action="MARKED_RESOLVED",
                    actor="Ops Manager",
                    note=action_note,
                )
                st.session_state["audit_flash_msg"] = (
                    f"Recorded MARKED_RESOLVED for {active_exc_id} ({inspected_order_id})."
                )
                st.rerun()
        with btn_col3:
            if st.button("Escalate", key=f"btn_escalate_{active_exc_id}", width="stretch"):
                record_audit_action(
                    exception_id=active_exc_id,
                    order_id=inspected_order_id,
                    action="ESCALATED",
                    actor="Ops Manager",
                    note=action_note,
                )
                st.session_state["audit_flash_msg"] = (
                    f"Recorded ESCALATED for {active_exc_id} ({inspected_order_id})."
                )
                st.rerun()

        bundle = load_order_inspector_bundle(inspected_order_id)
        col_erp, col_trk, col_inv = st.columns(3)

        with col_erp:
            st.markdown(f"#### 1. ERP Order (`{inspected_order_id}`)")
            if bundle["order"] is None:
                st.error(
                    f"**ORPHAN RECORD:** Order `{inspected_order_id}` does not exist in `orders` (ERP table)."
                )
            else:
                ord_rec = bundle["order"]
                erp_kv = pd.DataFrame(
                    [
                        ("Order ID", ord_rec["order_id"]),
                        ("Customer", f"{ord_rec['customer_name']} ({ord_rec['customer_tier']})"),
                        ("Email", ord_rec["customer_email"]),
                        ("ERP Status", ord_rec["erp_status"]),
                        ("Carrier & Zone", f"{ord_rec['carrier']} (Zone {ord_rec['zone']})"),
                        ("Lane", f"{ord_rec['origin']} → {ord_rec['destination']}"),
                        ("Weight", f"{ord_rec['weight_kg']:.1f} kg"),
                        ("Order Value", f"${ord_rec['order_value_usd']:,.2f}"),
                        ("Contracted Freight", f"${ord_rec['contracted_rate_usd']:,.2f}"),
                        ("Order Date (UTC)", ord_rec["order_date"]),
                        ("Promised SLA (UTC)", ord_rec["promised_date"]),
                    ],
                    columns=["Field", "Value"],
                )
                st.dataframe(erp_kv, width="stretch", hide_index=True)

        with col_trk:
            scan_count = len(bundle["tracking_df"])
            scan_label = "1 scan" if scan_count == 1 else f"{scan_count} scans"
            st.markdown(f"#### 2. Tracking Timeline (`{scan_label}`)")
            if bundle["tracking_df"].empty:
                st.warning(f"No carrier webhook tracking events recorded for `{inspected_order_id}`.")
            else:
                st.dataframe(
                    bundle["tracking_df"],
                    width="stretch",
                    hide_index=True,
                )

        with col_inv:
            bill_count = len(bundle["invoices_df"])
            bill_label = "1 bill" if bill_count == 1 else f"{bill_count} bills"
            st.markdown(f"#### 3. Invoice Ledger (`{bill_label}`)")
            if bundle["invoices_df"].empty:
                st.warning(f"No carrier billing invoices recorded for `{inspected_order_id}`.")
            else:
                invoice_cols_ordered = [
                    "invoice_id",
                    "amount_usd",
                    "raw_amount",
                    "original_currency",
                    "carrier",
                    "invoice_date",
                ]
                st.dataframe(
                    bundle["invoices_df"][invoice_cols_ordered],
                    width="stretch",
                    hide_index=True,
                    column_config={
                        "invoice_id": st.column_config.TextColumn("Invoice ID"),
                        "amount_usd": st.column_config.NumberColumn("Amount (USD)", format="$%.2f"),
                        "raw_amount": st.column_config.TextColumn("Raw Amount"),
                        "original_currency": st.column_config.TextColumn("Currency"),
                        "carrier": st.column_config.TextColumn("Carrier"),
                        "invoice_date": st.column_config.TextColumn("Invoice Date (UTC)"),
                    },
                )

    st.divider()

    # ------------------------------------------------------------------
    # Bottom Tabs: Grounded Comms, Workflow Audit Log, & Quarantine Table
    # ------------------------------------------------------------------
    tab_comms, tab_audit, tab_quarantine = st.tabs(
        [
            "📨 Top 3 Root Causes & Ready-to-Send Emails",
            f"📋 Workflow Audit Log ({len(audit_log_df)})",
            f"🛡️ Quarantined Records ({len(quarantine_df)})",
        ]
    )

    with tab_comms:
        comms_bundle = generate_all_comms()
        grounding = verify_comms_grounding(comms_bundle=comms_bundle)

        if grounding["verified"]:
            st.success(
                f"✅ **Database Grounding Verified (100% Exact SQLite Match)** — Verified "
                f"`{len(grounding['checked_order_ids'])}` Order IDs, "
                f"`{len(grounding['checked_invoice_ids'])}` Invoice IDs, "
                f"`{len(grounding['checked_event_ids'])}` Event IDs, "
                f"`{len(grounding['checked_timestamps'])}` UTC Timestamps, and "
                f"`{grounding['checked_dollar_figures_count']}` Dollar citations with **0 mismatches**."
            )
        else:
            st.error(f"Grounding Mismatches Detected: {grounding['mismatches']}")

        st.markdown("### Top 3 Highest-Dollar Exception Root Cause Diagnoses")
        for diag in comms_bundle["top_3_diagnoses"]:
            st.markdown(f"- {diag['diagnosis']}")

        email_col1, email_col2 = st.columns(2)
        with email_col1:
            dispute_email = comms_bundle["carrier_dispute_email"]
            st.markdown(
                f"### 1. Carrier Dispute Notice (`{dispute_email['carrier']}` — "
                f"`${dispute_email['total_claim_usd']:,.2f}`)"
            )
            st.text_area(
                "Carrier Dispute Notice",
                value=dispute_email["body"],
                height=360,
                disabled=True,
                label_visibility="collapsed",
            )
            with st.expander("📋 Copy Carrier Dispute Email (One-Click Copy)"):
                st.code(dispute_email["body"], language="text", wrap_lines=True)

        with email_col2:
            cust_email = comms_bundle["customer_update_email"]
            st.markdown(
                f"### 2. Enterprise Customer Update (`{cust_email['order_id']}` — "
                f"`{cust_email['customer_name']}`)"
            )
            st.text_area(
                "Enterprise Customer Update",
                value=cust_email["body"],
                height=360,
                disabled=True,
                label_visibility="collapsed",
            )
            with st.expander("📋 Copy Enterprise Customer Email (One-Click Copy)"):
                st.code(cust_email["body"], language="text", wrap_lines=True)

    with tab_audit:
        st.markdown(
            "Persistent operator audit trail stored in `audit_log` (`swiftship.db`), sorted newest-first. "
            "Re-running ingestion or reconciliation preserves all logged operator actions."
        )
        if audit_log_df.empty:
            st.info(
                "No workflow actions logged yet. Select any exception above and click "
                "**Approve Dispute**, **Mark Resolved**, or **Escalate** to record an audited action."
            )
        else:
            st.dataframe(audit_log_df, width="stretch", hide_index=True)

    with tab_quarantine:
        st.markdown(
            "Records rejected during idempotent ingestion due to missing primary/foreign keys, "
            "unrecognized carrier codes, unparseable dates, or corrupted monetary payloads."
        )
        st.dataframe(quarantine_df, width="stretch", hide_index=True)


if __name__ == "__main__":
    render_app()
