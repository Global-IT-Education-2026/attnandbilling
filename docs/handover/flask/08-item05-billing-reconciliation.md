# Item 05 · Billing reconciliation review

**Audit date:** 27 December 2026. **Review branch:** `codex/item05-billing-reconciliation`, based on main `257f78a`. **Status:** merged in PR #14; not deployed. F-005 remains on hold. The proposed [production feature review](09-production-feature-reconciliation.md) supersedes the exam/Meta/academy deferrals below without establishing full runtime parity.

## Verified production baseline

| Property | Observed value |
|---|---|
| Project / region | `global-it-edu-app` / `asia-south1` |
| Cloud Run service | `global-it-erp-production` |
| Serving revision at audit | `global-it-erp-production-postal-pr12-9caf7d9` |
| Immutable image digest | `sha256:1c698e93b8240c8c6608118ae7ca6e0e1f46e9d03040537b8b29e10daa1e0b6f` |
| Database / version | `global_it_erp_production` / MySQL `8.0.46-google` |
| Schema metadata | 152 tables, 1,585 columns, 85 foreign-key column relationships |
| Finance/admissions schema | All 12 tables and 111 required columns from `services/erp_schema.py` are present |
| HR schema observation | 19 `hr_` tables are present; this does not verify staff usage or payroll completeness |

Source files were read from the pinned container layers and hashed before comparison. The scoped inventory covered 75 Python/HTML files in billing, accuracy, services and selected root files: 61 matched main after line-ending normalization; 14 differed or existed only in production. This is not a complete inventory of every ERP module.

Database access was limited to version/database identity and `information_schema` tables, columns, indexes and foreign-key metadata, inside a read-only session. No customer, employee, password, token or financial rows were queried. No migrations, grants, data repair, deployment, scheduled jobs or recovery messages were performed.

The earlier request to merge named December branches is historical: those branches are no longer the current source of truth. Finance/HR migration files are on main now, but that alone does not establish complete source/runtime parity or financial data completeness.

## Confirmed gaps addressed by this review branch

| Finding | Proposed correction |
|---|---|
| Billing batch listing/enrollment loaded student and batch IDs without institute ownership filters | Scope the student, batch branch and course to the institute; refuse foreign or inactive targets before enrollment |
| Staff could rely on stale branch privileges or submit a different branch directly | Recheck active user and institute membership; use database branch privileges for the covered billing routes and validate submitted active branches |
| Financial child records could be resolved through inconsistent parent relationships | Guard invoice, receipt and installment IDs through tenant-matched parents; exclude foreign receipt rows from lists, totals and invoice document contexts, and suppress foreign creator names |
| Invoice booking differed between main and production | Bring the production helper/component into main, require an explicit active authorized booking branch, and never assign a fallback branch to the student |
| Course-duration propagation could update a malformed foreign-institute certificate sharing the course ID | Add the institute predicate to the certificate update |
| Production payment tabs and reminder payment-link behavior were missing from main | Preserve the online/offline tabs, independent forms and reminder links while retaining main's collection metadata, admission linkage, CSRF and correction controls |

The shared guard is `services/billing_scope.py`. It covers student creation/editing and billing batch endpoints; invoice creation/view/print/edit/SMS; receipt creation/view/print/edit/SMS; invoice/receipt/receivables lists; installment editing and reminder actions. It rejects missing/fallback or mismatched institutes, inactive/mismatched memberships, stale roles and platform/support sessions. Public signed-document download routes are not converted into staff-only routes.

Admins and staff with database-backed all-branch permission can choose any active branch of their institute. Limited staff can submit only their assigned branch for booking, collection and enrollment, and cannot edit another branch's student. Financial document reads remain institute-scoped; this change does not equate invoice origin with collection location. A staff member may collect at their authorized collection branch against an owned institute invoice booked elsewhere.

## Reconciliation decisions

| Source difference | Decision |
|---|---|
| `services/invoice_form.py`, `_invoice_admission_setup.html` | Bring across the production booking behavior/style; retain main's explicit new/existing admission choice and IDs |
| `receipt_new.html` | Bring across production's offline/online presentation; retain ledger collection branch/channel/reference and request key |
| `invoices.html` | Keep production's compatibility with legacy result shapes and main's separate credit display; never display negative dues |
| `receivables.html` | Keep production's payment-link message behavior and main's CSRF, correction reason and effective-date controls |
| Billing tenant checks, ledger-aware balances and correction-only edit paths present in main | Retain; do not copy production's older unscoped or direct-edit versions over them |
| `app.py` and Meta Leads integration | Deferred to a separate review; main does not yet register the deployed Meta Leads module |
| `services/branch_exam_grading.py`, `ccba_marks_workbook.py`, `final_exam_schedule.py` | Production-only exam functionality; preserve in production and reconcile with its module in a separate PR |
| `services/meta_lead_routes.py`, `services/batch_schedule.py` | Production-only/additional integration and academy-day behavior remain outside this billing patch |

Do not describe item 05 as fully closed, or deploy a wholesale rebuild from main on the strength of this PR alone. Additional module/source parity remains outstanding.

## Finance/admissions answers supported by code

1. **Balances:** `services/finance_ledger.py` calculates posted invoice value, receipts and write-offs plus dated adjustment deltas. Outstanding and credit are separate. `services/accuracy_reports.py` uses the dated ledger/report definitions. This is the contract retained in main; it is not proof that every deployed legacy billing form currently posts all those records.
2. **Receipts:** the ledger-aware main path calls `collections.payment`, which records a payment and allocates it through receipt rows and `receipt_details`, with an idempotency key. Legacy production billing paths do not all use that same path. Schema presence must not be treated as evidence of complete historical ledger linkage.
3. **Admissions:** `admissions.admission` creates one purchase/cohort record for a student/course, independent of invoice count. DFA defaults to Basics and Tally modules. Additional invoices can link their items to an existing admission. The scanned production invoice handler lacks main's admission-linking calls, so do not assume every existing invoice already has an admission.
4. **Advance returns:** `collections.return_advance` records money returned from an unallocated payment, limited to its remaining unallocated amount. It is not the same operation as an invoice refund adjustment. The dated collection/cash-event reporting includes advance-return events.
5. **Historical mappings and operational usage:** row-level reconciliation, HR usage confirmation, admissions mapping coverage and data backfill are not completed by this metadata/source audit.

## Review and future-release checks

Main already contains ledger-aware code paths selected by the existence of `finance_adjustments`; that table exists in production. A future billing release can therefore expose admission linkage, correction-only posted-value edits, ledger balances and required collection metadata together. Review those workflow differences before deployment; there is no silent historical backfill in this PR.

Before a future release, verify active staff memberships, bundle the new billing guard/helper/templates together, and check invoice creation, branch permissions, manual/online collection, repeat submissions, legacy document rendering, public signed downloads and invoice/admission history on an isolated candidate. Preserve the remaining production-only exam/CRM features. No deployment or production migration is authorized by this review task.

Tests use disposable SQLite/MySQL databases and mocked messaging/payment providers. They cover foreign IDs and malformed relationships, revoked/stale privileges, authorized and unauthorized branches, inactive branches, enrollment, invoice booking without student reassignment, and collection at a branch different from the invoice origin. Existing financial and gateway regressions are run alongside them.

## Validation evidence

All runs used disposable local databases and mocked external providers:

- Final billing, safe-export and student-payment-link suite: **154 passed**, including both SQLite and opt-in MySQL tests (`ERP_RUN_MYSQL_TESTS=1`). This includes the invoice view/print/public-context receipt regression and the real receivables handler/link context.
- Financial accuracy, manual/online collection and billing regression run: **138 passed** on SQLite/MySQL; later document/reminder additions are covered by the final run above.
- Export reports, reminder names, gender and PIN-code compatibility suite: **145 passed, 1 skipped**. The skipped opt-in MySQL export test was subsequently enabled and passed in the final 154-test run.
- JavaScript receipt tabs, checkout, reminders and PIN-code behavior: **39 passed** with `node --test`.
- All five reconciled Jinja templates parse successfully; `git diff --check` passes.
- AST comparison confirms `_auto_enable_portal`, `toggle_portal` and `reset_portal_password` are unchanged. No migrations, `modules/students`, root `scratch/` or F-005 decision documents were changed.

The local MySQL integration server is **9.4.0**, while production is **8.0.46-google**. These tests verify the supported queries on the available local engine; they do not replace an isolated candidate check on the production version before release. No production UI, actual payment or outgoing reminder was exercised during this task.

## Still open

- Full production-source reconciliation outside this billing scope, and final approval of the financial workflow differences above.
- Item 03 Head Office lock and item 04 one-way copy; neither is activated here.
- Remaining item 06 field/label/mapping decisions and historical export-access review.
- F-005 remains blocked by incorrect registered email addresses. No portal activation/reset or contact-data work is included.
