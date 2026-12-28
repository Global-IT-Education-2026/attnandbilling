# 05 · Which code runs in production

**From:** the Global IT ERP (Django) project · **Sent by:** Naveen Lakshman · **Added:** 11 December 2026
**Questions, plus one request (7).** The answers decide what we read for the 1 April 2027 billing cut-over.

## Item 05 review update · 27 December 2026

The approved first reconciliation pass is documented in [08 · Billing reconciliation](08-item05-billing-reconciliation.md). It records the current pinned production image and schema metadata, confirmed tenant/branch gaps, proposed fixes and deferred module differences. **The branch is for review only; no production code or data has changed during this task.**

All 12 finance/admissions tables and their 111 required columns are present in the audited production schema, and the migration files exist on main. Billing workflow and source parity remain separate questions: main and the deployed billing module differ in 23 functions. Production-only exam/CRM components still prevent closing the complete repository/runtime reconciliation request. F-005 stays on hold.

## Flask delivery update · 25 December 2026

**PR #9 is merged and deployed; complete production-source reconciliation remains open.** The release checkout was `main` at `abc64dbe16b3746ef3d82745671a4924a138a7d6`.

The released revision is `global-it-erp-production-handover-pr9-abc64db`, image digest `sha256:5daf30b065c34a5f2a14f193fd6bebeb5271774b9980c46d3e536c5ca87198a4`. A hash-guarded overlay on the previous pinned production image preserved production-only functionality. This does **not** establish that a complete rebuild from `main` reproduces every deployed file.

No migration was required or applied. Runtime settings, secret references, networking and existing scheduled jobs were preserved. Finance/admissions semantics, the complete schema inventory and remaining production-only code still need reconciliation before request 7 can be closed. See [07 · Release evidence](07-implementation-status.md).

The branch names, counts and commit below are the **11 December snapshot**, not a current branch inventory.

## What we found
Naveen exported the production database structure on 11 Dec 2026 (structure only, no rows). It has **152 tables**:
- **112** come from the code on `main` (`b50fe4f`).
- **32** come from migrations that exist **only on unmerged branches**:
  - `migrations/20261107_erp_data_accuracy.sql`: the finance and admissions ledger (`collection_payments`, `receipt_details`, `invoice_postings`, `finance_adjustments`, `advance_returns`, `allocation_requests`, `cash_event_details`, `accuracy_audit`, `course_admissions`, `admission_modules`, `invoice_item_admissions`, `training_assignments`);
  - `migrations/20261201_hr_staff_payroll.sql`: 19 `hr_*` tables;
  - `lms_program_shares`, `lms_final_exam_staff_marks`.
- The branches are stacked: `main` ← `codex/ccba-program-sharing` ← `codex/hr-staff-payroll` ← `codex/final-exam-improvement` (16 commits ahead of `main`, 8 Dec 2026).

We read these branches only. We changed nothing.

## Questions (answers please by **Fri 8 Jan 2027**, with the pack acceptance)
1. **Which commit or branch is deployed to production today?** Is it `codex/final-exam-improvement`?
2. **When will that code be on `main`?** Until then, the handover pack's line numbers (items 01–02) refer to `main`. The functions they name exist unchanged on the deployed branch, so the findings still apply.
3. **The finance ledger:**
   - Does every new payment, receipt, write-off and adjustment write to both the old tables (`invoices`, `receipts`, `installment_plans`, `bad_debt_writeoffs`) and the ledger?
   - Which one is the source of truth for balances and reports?
   - Our daily comparison and the 1 April migration must reconcile with the figures Flask shows.
4. **`advance_returns`:** is this money returned to a student (a refund)? How is it shown on the student's statement?
5. **The HR module:** is it in use at Head Office for staff attendance, leave and payroll? (This affects our later planning, not 1 April.)
6. **Schema changes:** please include the ledger and `course_admissions` in the two weeks' notice of schema changes (item 04 §5).

## Request (Naveen, 11 Dec 2026)
7. **Please merge the deployed branch, `codex/final-exam-improvement`, into `main`**, so the repository matches production.
   - **Why:** we read `main` to learn the business rules. Today it is 16 commits behind what runs, including the whole finance ledger. From then on, please keep `main` the deployed code.
   - **When:** by **Fri 8 Jan 2027**, with the answers above, or tell us your date.
   - **If you deploy from a release branch on purpose,** tell us its name, and we'll read that instead.
