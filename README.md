# SwiftShip Logistics — Freight Audit & SLA Reconciliation Control Tower

- **🚀 Live Dashboard:** [PASTE YOUR LIVE STREAMLIT URL HERE] *(Public access — no login, setup, or external API key required)*
- **📄 Customer Handover Pack:** [./CUSTOMER_HANDOVER.md](./CUSTOMER_HANDOVER.md)
<!-- **Walkthrough Video (2–3 min):** [Link here] -->

---

## Overview

SwiftShip Logistics' operations and finance data sit fragmented across ERP order exports (`erp_orders.csv`), carrier tracking webhooks (`carrier_webhooks.json`), and multi-currency freight invoices (`billing_invoices.json`). This control tower unifies all three feeds into a normalized SQLite ledger (`swiftship.db`) to automatically surface carrier billing overcharges, SLA delivery breaches, stalled in-transit shipments (`>48h`), and orphan/contradictory records. Every dollar figure is computed deterministically in pure Python (`Decimal`) and SQL with zero LLM or external API dependencies. Corrupted source payloads are quarantined rather than dropped, ingestion is strictly idempotent across re-runs, and all outbound dispute/customer emails pass a programmatic SQLite grounding check before display.

---

## Verified Snapshot Metrics

All figures below are deterministically verified by `python verify.py` and exported in `verified_metrics.txt`:

| Metric | Verified SQLite Value | Notes / Breakdown |
| :--- | :--- | :--- |
| **Snapshot Reference Clock** | `2026-12-30T12:00:00Z` | Fixed `SNAPSHOT_NOW` for 100% reproducible SLA & `>48h` stalled checks |
| **ERP Orders (`orders`)** | **76** clean (`85` raw) | `5` duplicate exports ignored · `4` corrupted rows quarantined |
| **Tracking Scans (`tracking_events`)** | **277** clean (`293` raw) | `12` duplicate webhook retries ignored · `4` malformed payloads quarantined |
| **Billing Invoices (`invoices`)** | **79** clean (`88` raw) | Normalized from `USD`, `EUR`, `GBP`, `INR` · `5` duplicates ignored · `4` quarantined |
| **Quarantined Records (`quarantine`)** | **12** isolated (`0` crashes) | `4` ERP · `4` Webhooks · `4` Invoices — each stored with raw payload & `error_reason` |
| **Total Monthly $ at Risk** | **$18,904.43** (`46` exceptions) | Overcharges `$6,122.53` (16) · SLA `$5,452.22` (14) · Stalled `$4,759.68` (7) · Orphan/Conflict `$2,570.00` (9) |
| **SLA Breach Rate** | **20.00%** (`14 / 70` active) | **Enterprise:** `30.00%` (`9 / 30` orders) · **Standard:** `12.50%` (`5 / 40` orders) |
| **Overcharges Found** | **$6,122.53** (`16` invoices) | Exceeds contracted rate + `3.0%` tolerance, duplicate bills, or cancelled-order bills |
| **Top 3 Systemic Fixes** | **#1 `$2,369.27`** · **#2 `$2,360.16`** · **#3 `$2,154.92`** | #1 `MetroHaul` Overcharge Dispute (6) · #2 `ApexCargo` SLA Recovery (6) · #3 `ApexCargo` Overcharge Dispute (6) |
| **Top 3 Single-Order Leaks** | **#1 `$1,168.40`** · **#2 `$981.52`** · **#3 `$789.85`** | #1 `ORD-1004` (`FastFreight` Stalled) · #2 `ORD-1017` (`ApexCargo` Stalled) · #3 `ORD-1029` (`ApexCargo` Stalled) |

---

## Assignment Coverage Checklist

| Requirement | Implementing File(s) | What Is Verified |
| :--- | :--- | :--- |
| **Part A: Safe, Idempotent Ingestion & Quarantine** | `ingest.py`, `db.py`, `generate_data.py` | Normalizes mixed date formats to ISO-8601 UTC and `USD`/`EUR`/`GBP`/`INR` symbols/codes to 2-decimal USD; double-run idempotency keeps all table counts identical; routes 12 bad records to `quarantine`. |
| **Part B: 3-Way Reconciliation & Exact Dollar Impact** | `reconcile.py`, `config.py` | Deterministically flags `BILLING_OVERCHARGE`, `SLA_BREACH`, `STALLED_SHIPMENT`, and `ORPHAN_OR_CONFLICT`; sum-by-type equals sum-by-carrier equals `$18,904.43` to the exact cent. |
| **Part C: Root Causes, 2 Emails & Grounding Check** | `comms.py` | Generates Top 3 root-cause diagnoses, `MetroHaul` Carrier Dispute Notice (`$2,369.27`), and `Stratos Cloud Hardware` Enterprise Update (`ORD-1058`, `$707.48` credit); `verify_comms_grounding()` verifies 10 orders, 9 invoices, 4 events, and 40 dollar citations with 0 mismatches. |
| **Part D: Executive Handover Pack** | [CUSTOMER_HANDOVER.md](./CUSTOMER_HANDOVER.md) | Executive narrative, financial recovery priorities, and operational rollout plan citing exact figures from `verified_metrics.txt`. |
| **Live Dashboard** | `app.py`, `.streamlit/config.toml`, `requirements.txt` | Auto-initializes on cold boot; 4 executive KPI cards, Carrier/Tier/Type filters, Plotly impact charts, Top 3 Fixes, side-by-side 3-column inspector (ERP Order · Chronological Tracking Timeline · Invoice Ledger), Comms tab with green grounding badge, and Quarantine viewer. |
| **Stretch Features Completed** | `app.py`, `db.py`, `verify.py` | **Operator Action Workflow & Persistent Audit Log:** In-app **Approve Dispute**, **Mark Resolved**, and **Escalate** controls with optional notes backed by SQLite `audit_log` (`record_audit_action`), live `workflow_status` column in the Exception Inspector, newest-first **Workflow Audit Log** tab (preserved across ingestion/reconciliation re-runs), plus a 7-stage automated verification suite (`verify.py`) with headless Streamlit `AppTest` smoke testing. |

---

## Architecture & Repository Map

| File | Role |
| :--- | :--- |
| `config.py` | Central business constants: `SNAPSHOT_NOW`, 4-carrier rate card + zone surcharges, fixed FX rates, `3.0%` overcharge tolerance, SLA penalty rates (`15%`/`5%`), stalled risk exposure (`25%`/`10%`), and `round_usd()`. |
| `generate_data.py` | Deterministic (`seed=42`) synthetic messy dataset generator writing `erp_orders.csv`, `carrier_webhooks.json`, and `billing_invoices.json` to `data/raw/`. |
| `db.py` | SQLite schema (`orders`, `tracking_events`, `invoices`, `quarantine`, `exceptions`, `audit_log`), lock-safe `reset_db()`, and `record_audit_action()`. |
| `ingest.py` | Idempotent ETL normalizer for mixed timestamps and currencies; deduplicates retries via `INSERT OR IGNORE` and isolates corrupt payloads into `quarantine`. |
| `reconcile.py` | Pure Python + SQLite 3-way reconciliation engine computing record-level exceptions, SLA tier breach splits, carrier/type rollups, and Top 3 fixes. |
| `comms.py` | Template-free SQL-backed generator for Top 3 diagnoses and 2 ready-to-send emails, paired with regex-based `verify_comms_grounding()`. |
| `app.py` | Single-screen Streamlit control tower with zero-setup cold-boot initialization, 3-system deep-dive record inspector, and operator audit workflow. |
| `verify.py` | End-to-end 7-stage automated test suite (fault checks, idempotency, quarantine, exact-cent math, grounding, `audit_log` persistence, headless `AppTest`) and `verified_metrics.txt` exporter. |
| `CUSTOMER_HANDOVER.md` | Customer-facing Forward Deployed Engineer executive summary, recovery roadmap, and governance handover pack. |

### Key Design Decisions
- **Strict Idempotent Ingestion:** Primary keys (`order_id`, `event_id`, `invoice_id`) combined with `INSERT OR IGNORE` prevent duplicate rows from webhook retries or re-exported files, while a SHA-256 `(source_system, record_fingerprint)` `UNIQUE` constraint ensures `quarantine` never duplicates bad rows on re-runs either.
- **Deterministic `SNAPSHOT_NOW` Pinning:** Anchoring overdue SLA checks and `>48h` stalled-shipment elapsed times to `SNAPSHOT_NOW = "2026-12-30T12:00:00Z"` guarantees that live dashboard numbers match `CUSTOMER_HANDOVER.md` regardless of which day a reviewer opens the app.
- **Exact-Cent Financial Arithmetic:** All rate-card, FX, tolerance (`3.0%`), and penalty rules live in `config.py` using `Decimal` (`ROUND_HALF_UP`), and SQL rollups aggregate integer cents (`SUM(ROUND(dollar_impact * 100))`) so breakdowns reconcile to `$18,904.43` with zero floating-point drift.
- **Zero-Hallucination Grounding Verification:** Rather than trusting string formatting blindly or calling an LLM, `verify_comms_grounding()` in `comms.py` extracts every ID, timestamp, and `$X,XXX.XX` token from generated diagnoses and emails and asserts 100% presence and line-item sum equality against SQLite.

---

## Run & Verify Locally

**macOS / Linux:**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python verify.py
streamlit run app.py
```

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python verify.py
streamlit run app.py
```
