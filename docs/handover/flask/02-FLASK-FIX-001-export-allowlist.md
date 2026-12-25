# Handover 02 · FLASK-FIX-001: Restrict data export to admins and a fixed allow-list of tables and columns

**For:** the Flask team (`naveenlakshman/attnandbilling`). This is a suggested fix. The Flask team decides how to build and release it. The Django project makes no change to the Flask repo.
**Fixes:** F-001 (CRITICAL), F-002 (HIGH), F-003 (MEDIUM); checks F-004 · **Rough size:** small (step 1) + medium (step 2)
**Requested dates:** step 1 within **two working days** of receiving this pack · step 2 within **two weeks**

## Why
An institute admin who downloads "Export all tables" today gets other institutes' data and the platform-owner password hash. Both export features also include password hashes and public document tokens ([01 · Security findings](01-security-findings.md)). Admins still need an Excel or CSV backup of their **own** institute's business data.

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

**Proposed allow-list (Naveen to confirm):**

| Table | Filter | Columns |
|---|---|---|
| `branches` | `institute_id = ?` | all |
| `courses` | `institute_id = ?` | all |
| `batches` | `branch_id IN (branches of institute)` | all |
| `students` | `institute_id = ?` | all **except** `password_hash`, `password_changed_at` |
| `student_batches` | `student_id IN (students of institute)` | all |
| `leads`, `followups` | `institute_id = ?` / via `leads` | all |
| `invoices` | `institute_id = ?` | all **except** `sms_token` |
| `invoice_items`, `installment_plans` | via `invoices` of institute | all |
| `receipts` | `institute_id = ?` | all **except** `sms_token` |
| `bad_debt_writeoffs`, `expenses`, `expense_categories` | `institute_id = ?` | all |
| `attendance_records` | `batch_id IN (batches of the institute's branches)` | all |
| `certificates` | `student_id IN (students of institute)` | all |
| `users` | `institute_id = ?` | `id, full_name, username, role, phone, branch_id, is_active, created_at`, **no** `password_hash` |

Column lists are written out in full in code (not "all except"), so a new sensitive column added later is excluded by default.

## Tables and owners
Flask-owned tables only, read-only access. No schema change.

## Screens
`/import-export/` dashboard: the button label says "Export my institute's data (Excel)". `/reports/` export links are unchanged.

## Tests needed (in the Flask repo)
- Two institutes with data in every allow-listed table: institute A's admin export contains **zero** rows of institute B (check every sheet).
- No column named like `password`, `token` or `secret` appears in any export (both routes).
- A non-admin gets 403. An unresolved institute is refused. `/reports/export/platform_accounts` and other unlisted names are refused.
- A cell `=1+1` is written as `'=1+1`.
- An activity-log entry is created per export.

## Rollout
1. Step 1 (switch-off) as a hotfix if step 2 needs more than a day or two.
2. Step 2 on Flask staging, test, then production (Naveen approves the deploy).
3. After release: Naveen checks the request logs and decides on password rotation (F-001 actions 2–4).

## Rollback
Redeploy the previous Cloud Run revision. Step 1 can stay in place on its own.
