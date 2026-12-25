# Handover 02 · FLASK-FIX-001: Restrict data export to admins and a fixed allow-list of tables and columns

**For:** the Flask team (`naveenlakshman/attnandbilling`). This is a suggested fix. The Flask team decides how to build and release it. The Django project makes no change to the Flask repo.
**Fixes:** F-001 (CRITICAL), F-002 (HIGH), F-003 (MEDIUM); checks F-004 · **Rough size:** small (step 1) + medium (step 2)
**Requested dates:** step 1 within **two working days** of receiving this pack · step 2 within **two weeks**

## Flask delivery update · 25 December 2026

**Step 2 is complete and deployed in PR #9 (`abc64db`); no temporary switch-off is needed for the current export routes.** No database migration was required.

- Both routes share the 17-table allow-list and explicit safe columns in `services/data_exports.py`.
- Authorization rechecks an active admin user and active institute-admin membership. Staff, support, fallback tenants and mismatched tenant sessions are refused.
- Child rows are checked through owning parents, plus their own institute field where present. Student/batch links require an owned student and batch; attendance requires an owned student, batch and branch.
- Formula-like text is escaped in CSV and Excel, including leading whitespace/BOM/control characters. Numeric negative amounts remain numeric. Financial names and existing ledger totals are preserved.
- An activity-log insert must succeed before download. Responses use `private, no-store` and `nosniff` headers. Unknown/system tables, including `activity_logs`, are excluded.
- The dashboard describes an institute business export; the unsupported raw activity-log CSV link was removed.

The production image passed **83 tests**, with one MySQL integration test skipped in the build container. MySQL validation passed before merge. Live verification compared every sheet and CSV with independent ownership queries for institutes 1 and 2. See [07 · Release evidence](07-implementation-status.md).

## Why
Before this fix, an institute admin who downloaded "Export all tables" received other institutes' data and the platform-owner password hash. Both export features also included password hashes and public document tokens ([01 · Security findings](01-security-findings.md)). Admins still need an Excel or CSV backup of their **own** institute's business data.

## Step 1 · S · Switch off the unsafe export (ship first if step 2 can't ship quickly)
- `GET /import-export/export/all-tables` returns 404 (or redirects to the dashboard with "This export is temporarily unavailable").
- Hide the button on `templates/import_export/dashboard.html`.

**Acceptance criteria**
- *Given* any logged-in user, *when* they request `/import-export/export/all-tables`, *then* no file is returned.

## Step 2 · M · Allow-listed export
**Acceptance criteria**
1. **Admins only, of the current institute.** *Given* a user who isn't an institute admin (or a platform-support session without explicit permission), *when* they request either export, *then* they get 403 and nothing is exported. *Given* the current institute can't be resolved, *then* the export is refused. No fallback to institute 1 (F-004).
2. **Fixed allow-list of tables, with an explicit filter for each.** The export covers **only** the tables below. Each has a written tenant filter, and a table not on the list can never be exported (no `SHOW TABLES`, no table name from the URL used in SQL).
3. **Fixed column list per table. Never `SELECT *`.** Never exported: `password_hash`, `password_changed_at`, `sms_token`, any `*token*`, `secret_reference`, `verification_token`, `payment_session_id`, OTP fields.
4. **Platform and system tables are never exported:** `platform_accounts`, `platform_support_sessions`, `subscription_plans`, `institute_integrations`, `institute_domains`, `tenant_*`, `backup_*`, `student_creation_requests`, `counselling_otp_challenges`.
5. **Formula injection:** any cell starting with `=`, `+`, `-` or `@` is prefixed with `'` in both Excel and CSV.
6. **Audit:** every export writes an activity-log entry (user, institute, tables, time).
7. `GET /reports/export/<table_name>` uses the same allow-list and column lists (shared function), so it no longer returns `password_hash` or `sms_token`.

**Implemented table scope:** the table summarizes business fields. The fully enumerated, authoritative column lists are `EXPORT_COLUMNS` in `services/data_exports.py`; runtime "all columns" and "all except" selection are not used.

| Table | Filter | Columns |
|---|---|---|
| `branches` | `institute_id = ?` | explicit business columns from `EXPORT_COLUMNS` |
| `courses` | `institute_id = ?` | explicit business columns from `EXPORT_COLUMNS` |
| `batches` | `branch_id IN (branches of institute)` | explicit business columns from `EXPORT_COLUMNS` |
| `students` | `institute_id = ?` | explicit student business fields; no authentication fields |
| `student_batches` | owned student **and** batch belonging to an institute branch | explicit business columns from `EXPORT_COLUMNS` |
| `leads`, `followups` | `institute_id = ?` / via `leads` | explicit business columns from `EXPORT_COLUMNS` |
| `invoices` | `institute_id = ?` | explicit financial fields; no public document tokens |
| `invoice_items`, `installment_plans` | via `invoices` of institute | explicit business columns from `EXPORT_COLUMNS` |
| `receipts` | `institute_id = ?` | explicit financial fields; no public document tokens |
| `bad_debt_writeoffs`, `expenses`, `expense_categories` | `institute_id = ?` | explicit business columns from `EXPORT_COLUMNS` |
| `attendance_records` | owned student, owned batch and owned branch | explicit business columns from `EXPORT_COLUMNS` |
| `certificates` | `student_id IN (students of institute)` | explicit business columns from `EXPORT_COLUMNS` |
| `users` | `institute_id = ?` | `id, full_name, username, role, phone, branch_id, is_active, created_at`, **no** `password_hash` |

Column lists are written out in full in code (not "all except"), so a new sensitive column added later is excluded by default.

## Tables and owners
Business rows are read without modification. Successful exports insert an activity-log record. No schema change was required.

## Screens
`/import-export/` dashboard: the button label says "Export my institute's data (Excel)". Business export links remain available; the raw `activity_logs` CSV link was removed because system tables are outside the allow-list.

## Acceptance tests (implemented; results in item 07)
- Two institutes with data in every allow-listed table: institute A's admin export contains **zero** rows of institute B (check every sheet).
- No column named like `password`, `token` or `secret` appears in any export (both routes).
- A non-admin gets 403. An unresolved institute is refused. `/reports/export/platform_accounts` and other unlisted names are refused.
- A cell `=1+1` is written as `'=1+1`.
- An activity-log entry is created per export.

## Original rollout plan (step 2 completed)
1. Step 1 (switch-off) as a hotfix if step 2 needs more than a day or two.
2. Step 2 on Flask staging, test, then production (Naveen approves the deploy).
3. **Still open:** historical access-log review and any credential-rotation decision (F-001 actions 2–4). Neither was carried out by this release.

## Rollback
The retained previous serving revision is `global-it-erp-production-cert-pr8-26e9be6`. Reverting to it also removes these export protections; assess that impact before rollback. See [07](07-implementation-status.md) for release identifiers.
