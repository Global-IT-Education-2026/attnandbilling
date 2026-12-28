# Production exam, Meta routing and academy-day reconciliation

**Date:** 28 December 2026. **Branch:** `codex/production-feature-reconciliation`. **Base:** main `0ef424e` (PR #14). **Status:** proposed for review, not deployed. F-005 remains on hold.

## Verified source and restored behavior

Read-only Cloud Run/registry checks confirmed revision `global-it-erp-production-postal-pr12-9caf7d9`, image `sha256:1c698e93b8240c8c6608118ae7ca6e0e1f46e9d03040537b8b29e10daa1e0b6f`. The inventory recovered 322 Python/HTML files across the app root, modules, services and templates. [Source hashes](production-feature-source-manifest.json) record the reconciled files. No production business data was queried or changed.

| Feature | Reconciled behavior |
|---|---|
| Manual exam scheduling | Branch preview, explicit admin confirmation, audited creation/rescheduling, skip attempted exams and programs with no questions |
| Assignment review | Pending assignment details and direct assignment-tab links; staff approval accepts completion/project evidence |
| Staff grading | Preserve institute 2 / branch 3 configuration: MCQ /50, assignments /40, attendance /10, direct entry and bounded Excel round-trip |
| CCBA retakes | Preserve program 26 configuration: below 25/50 MCQ permits a pending retake request requiring staff approval; retain history and reviewed marks; prevent duplicate pending requests |
| Certificates | Staff-reviewed/manual issuance for the graded branch, including the student-page automatic-issuance gate; retain general certificate delay and program/course resolution |
| Meta routing | Register `/admin/meta-leads/mappings`, CRM access and admin navigation; validate active owned course/batch/branch/counsellor mappings; display scoped review counts |
| Academy days | Inclusive start summaries using each institute's weekdays and holidays; retain IST day handling and end summaries |
| Batch management | Preserve progress displays and linked inactive-course choices; only the database admin role can change an existing start date |

These institute/branch/program IDs deliberately preserve deployed configuration; this PR does not enable the grading policy for every institute. Manual scheduling is an explicit administrator exception accepting offline evidence and deferred fee settlement, recorded in its audit description. Application approval can accept project evidence without rewriting submission records. The certificate service retains financial, invoicing and profile gates; graded-branch force issuance cannot bypass reviewed eligibility.

## Safeguards retained or added

- Reuse PR #14's fresh active-user/membership contract on new staff endpoints. Deny stale roles, fallback/mismatched institute sessions and platform/support access. Retain CSRF.
- Validate Meta mappings before contacting the separate routing store. Return an unavailable response if its credentials/storage are absent. Do not reassign or replay inbox notifications.
- Write the institute explicitly on new manually scheduled applications; the recovered production insert omitted it.
- Require consistent student/program/application/attempt institute ownership for reviewed marks and workbook rows. Do not accept malformed stamps as an alternate ownership path.
- Serialize bulk confirmations and use current reads after locking to prevent repeated/concurrent requests creating duplicate applications.
- Scope existing expired-batch housekeeping to the explicit session institute and owned student enrollments. Its previously unscoped writes were discovered during dump testing.
- Retain main's billing/ledger corrections, export security and dated admission transfer/roster guards. Older production financial mutation paths are not copied over them.

## Migration and storage

`migrations/20261228_final_exam_staff_marks.sql` records the additive table already present in the supplied dump, including institute/attempt key, mark bounds, reviewer and timestamp. It contains no backfill or UPDATE/DELETE. Apply it explicitly on an installation missing the table. Keep reviewed marks on code rollback. The existing Docker exclusions omit SQL files; startup is not a migration runner.

Meta configuration remains external: `META_ROUTING_DB_PASSWORD`, `META_ROUTING_DB_USER`, `META_ROUTING_DB_NAME`, and either `META_ROUTING_DB_UNIX_SOCKET` or `META_ROUTING_DB_HOST`/`META_ROUTING_DB_PORT`. No secrets are committed. The local Meta account had SELECT/INSERT/UPDATE on routes and SELECT on notifications. The external webhook receiver/worker is unchanged and is not deployed here.

## SQL-dump testing and actual effects

The user-provided `instance/28_12_2026.sql`, SHA-256 `0b5ce573d9b7a80705947bedf07f7050d670a0516948bccffa5ed5285629fee5`, was restored into separate local schemas `erp_features_local` and `erp_features_meta_local` on Docker MySQL **8.0.46**. The original dump and existing ERP were left unchanged.

All **155 tables / 278,094 rows** were inventoried. The staff-marks migration changed no schema or data because its table already exists. Local-only accounts/grants were created in MySQL system privilege tables outside these application tables.

**GET requests are not assumed read-only:** opening the batch list runs existing expiry housekeeping. The tests observed active-to-completed updates in `batches` and `student_batches`, including their update timestamps. The branch retains that behavior but confines it to the request institute and owned enrollments. Exact final counts are recorded below. No other application tables, row counts or schema definitions changed.

| Local table | Updated rows | Columns | Transition | Institute |
|---|---:|---|---|---|
| batches | 3 | status, updated_at | active to completed | 1 |
| student_batches | 3 | status, updated_at | active to completed | 1 |


Mutating exam/Meta/role regressions used disposable synthetic databases, not personal dump records. They exercise scheduling, concurrency, marks, retake history, Meta upserts/review isolation, certificate restrictions, start-date roles and cross-institute expiry protection.

## Existing exam data blocker (PR #15 snapshot)

The approved follow-up [Branch 3 repair review](10-branch3-exam-institute-repair.md) corrects these stamps in a fresh local dump copy only. The historical observations below remain the PR #15 baseline; production has not been repaired.

Read-only checks on this dump found **60 applications** and **53 attempts** with institute stamps differing from their students, or null. These counts overlap; they do not represent 113 distinct students. There are **zero fully consistent staff-graded attempts** for institute 2 / branch 3 in this dump. These are dump observations, not a new audit of current production rows.

Those records remain unchanged and fail closed. The HTTP test confirms rejection of an inconsistent result; it is not counted as a successful graded-result render. The workbook may have no eligible rows for this cohort until the data is reviewed. Consistent grading, retake and certificate flows are covered by synthetic SQLite/MySQL records.

A separate reviewed repair must establish each record's student, institute, program and history. Do not relax checks, bulk-copy institute IDs or schedule replacement attempts over existing results as an implicit repair.

## Verification and release boundary

- Broad exam/certificate, batch, billing and safe-export suite: **284 passed, 1 skipped**.
- Final feature/housekeeping regressions: **80 passed, 1 skipped**.
- The deliberate SQLite skip covers a MySQL-only Meta integration, which passed on MySQL.
- Unit/integration MySQL: **9.4.0**; dump-based Docker MySQL: **8.0.46**. These are distinct from the Google production build.
- JavaScript classroom, checkout, receipt, reminder and PIN-code regressions: **45 passed**.
- Dump-based HTTP checks: **60 passed** across institutes 1, 2, 3 and 5, covering anonymous denial, Meta, exam preview/listing, workbook headers, academy/batch pages, certificates and neighboring billing/HR pages.
- The final local image `erp-feature-reconciliation:review` is healthy on the internal lab network with no published host port. SQL/configuration files are excluded from the image.
- No activation/reset work, password/contact updates, external messages, production migrations, new scheduled jobs or deployment occurred.

This is the requested exam/Meta/academy reconciliation, not a wholesale production copy. Main's security and ledger differences are intentional. Other production dashboard/today metrics, CRM follow-up reminders/lead-branch validation and report presentation differences remain outside this PR. Full repository/runtime parity is not established. Items 03/04 and other intake decisions remain open.

F-005 remains blocked by incorrect registered emails. This PR neither implements nor enables activation or recovery. **Review only; do not merge or deploy automatically.**

Reproduce the final focused checks with ERP_RUN_MYSQL_TESTS=1 and pytest on tests/test_production_feature_reconciliation.py, tests/test_batch_planner_progress.py and tests/test_staff_batch_schedule_progress.py. The broader suite also includes tests/test_final_exam_improvement.py, tests/test_batch_schedule.py, tests/test_certificate_issue_search.py, tests/test_automatic_certificate_candidates.py, tests/test_certificate_verification_tokens.py, tests/test_billing_reconciliation.py and tests/test_safe_data_exports.py.
