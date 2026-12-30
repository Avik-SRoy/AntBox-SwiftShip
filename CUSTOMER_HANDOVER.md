# SwiftShip Logistics — Operations Handover & 30-Day Recovery Plan

**Prepared for:** VP of Operations, SwiftShip Logistics  
**Date:** 31 December 2026  
**Live Control Tower:** `[https://swiftship-controltower-antbox.streamlit.app/]`

After Reconciling SwiftShip's order book, carrier tracking updates, and billing ledger across **70 orders**, **277 carrier scans**, and **79 invoices** uncovered **$18,904.43 in monthly exposure** across **46 verified exceptions**, along with **12 unreadable records** quarantined safely so that they can be examined without distorting reports. Your team can pursue **$6,884.35** (36%) of that exposure immediately today using the top three priority actions and the already verified ready-to-send notifications in the dashboard.

## 1. Diagnosis: Where the Money Is Going

SwiftShip's losses come from four recurring lapses between what was promised to customers, what actually travelled in transit, and what carriers billed.

| Issue Type | Monthly $ at Risk | What Is Happening |
| :--- | :--- | :--- |
| **Carrier Billing Overcharges** | $6,122.53 | 16 disputable carrier invoices billed above contracted rates (beyond 3% tolerance), duplicated, or billed on cancelled orders. |
| **Late-Delivery (SLA) Penalties** | $5,452.22 | **20.0%** overall breach rate (14 of 70 orders); hitting **30.0%** of Enterprise orders (9/30) vs. **12.5%** of Standard orders (5/40). |
| **Stalled Shipments (>48 hrs silent)** | $4,759.68 | Active shipments sitting untouched at hubs with risk of re-shipment and penalties (for example, Enterprise order `ORD-1004` stuck 66 hours at Memphis Hub, putting `$1,168.40` at risk). |
| **Unmatched or Conflicting Records** | $2,570.00 | Carrier bills or tracking scans pointing to unknown order IDs or showing contradictory delivery statuses. |

**Carrier exposure breakdown:** **ApexCargo** drives the largest leak at **$7,001.45** (37% of total risk), followed by **FastFreight** (**$4,394.44**), **MetroHaul** (**$4,225.17**), and **QuickLine** (**$3,283.37**).

**Top 3 fixes worth the most money ($6,884.35 combined):**
1. **MetroHaul billing overcharge & duplicate invoice dispute — $2,369.27 (6 invoices):** Ready-to-send dispute notice is drafted in the dashboard listing every invoice ID and contracted rate.
2. **ApexCargo late-delivery SLA penalty recovery — $2,360.16 (`[X]` records):** Hold monthly settlement discussions until late-delivery penalties on breached shipments are credited.
3. **ApexCargo billing overcharge & duplicate invoice dispute — $2,154.92 (`[X]` records):** Flag and hold overbilled invoices before the next accounts-payable run.

## 2. Day 1 and the Next 30 Days

| Phase | What Works / What Changes | Owner & Access Needed |
| :--- | :--- | :--- |
| **Day 1 (Live Today)** | Live control tower is active on current exports. Ops can inspect all 46 exceptions side by side, and log approvals/escalations in the Audit Log. | **Ops Manager**  |
| **Week 2** | Replace manual CSV/JSON exports with an automated daily sync of ERP orders and carrier billing ledgers, locked to Finance's signed carrier rate cards. | **SwiftShip IT & Finance**  |
| **Week 3** | Connect live carrier tracking feeds from ApexCargo, FastFreight, MetroHaul, and QuickLine so Ops gets alerted as soon as any Enterprise shipment goes silent for 48 hours. | **SwiftShip IT & Carrier Reps**  |
| **Week 4** | Match received carrier credit memos against disputed invoices, run formal vendor reviews with ApexCargo and MetroHaul, and transfer full weekly review cadence to Ops. | **VP of Ops & Finance Lead** |

## 3. Operations Runbook: When Something Breaks

**When a carrier tracking feed stops updating:**
1. **Spot the pattern:** Check whether new "Stalled Shipment" alerts spike on one carrier alone with zero fresh scan timestamps since the last refresh.
2. **Hold automatic credits:** Pause proactive customer delay credits until you verify whether parcels are genuinely stuck or only the carrier's tracking feed is delayed.
3. **Verify and escalate:** Look up two flagged shipments directly on the carrier's web portal. If the feed is down, raise a priority ticket with the carrier's account rep and notify the Enterprise Account Lead.
4. **Recover cleanly:** Once the carrier backfills missed updates, click **"Re-run Idempotent Ingestion & Reconcile"** in the sidebar. Previously loaded orders, invoices, and logged Ops actions remain untouched with zero duplicates.

**When quarantined records pile up (currently 12: 4 ERP, 4 tracking, 4 billing):**
1. **Daily triage:** Spend five of the day checking the Quarantine table. Escalate immediately to IT if more than 15 records fail in one batch; this usually means an ERP or carrier renamed a column or changed its date format.
2. **Group by failure reason:** Review the plain-English error notes (missing carrier code, unreadable date, invalid currency or amount).
3. **Fix at the source:** Request a corrected file from the carrier for broken billing/tracking rows, and update missing fields inside the ERP so future exports stay clean.
4. **Re-run and confirm:** Reload the corrected batch and confirm the quarantine count drops back toward zero.

## 4. 30-Day KPIs: Proving the Money Is Coming Back

| KPI | Baseline Today | 30-Day Target | Why It Matters |
| :--- | :--- | :--- | :--- |
| **Total Monthly $ at Risk** | $18,904.43 | Under $9,000.00 | Proves overall leakage has been cut by >50%. |
| **Overcharges Recovered** | $0 of $6,122.53 | ≥80% credited ($4,900+) | Direct cash returned to SwiftShip's bottom line. |
| **Enterprise SLA Breach Rate** | 30.0% (9/30) | Under 12.0% | Protects VIP accounts and lowers automatic penalty payouts. |
| **Quarantined Record Clearance** | 12 open rows | Resolved within 24 hrs | Keeps daily financial reports clean without manual patching. |
| **Manual Reconciliation Effort** | ~15–20 hrs/week | Under 2 hrs/week | Shifts Ops time from spreadsheet hunting to cash recovery. |