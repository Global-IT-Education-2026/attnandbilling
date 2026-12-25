# 05 · Which code runs in production

**From:** the Global IT ERP (Django) project · **Sent by:** Naveen Lakshman · **Added:** 11 December 2026
**Questions, plus one request (7).** The answers decide what we read for the 1 April 2027 billing cut-over.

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
