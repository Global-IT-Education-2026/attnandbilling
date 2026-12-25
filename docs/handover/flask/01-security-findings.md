# Handover 01 · Security findings in the Flask ERP

**For:** the Flask team · **From:** the Global IT ERP (Django) project, via Naveen · **Date:** 11 December 2026

A read-only review of the live Flask ERP (`naveenlakshman/attnandbilling`), ranked by severity. The Django project **never changes the Flask repo**. These findings are handed to you to fix in your own way and release process. The fix we suggest for F-001 to F-004 is [02 · FLASK-FIX-001](02-FLASK-FIX-001-export-allowlist.md).

## Flask delivery update · 25 December 2026

**F-001–F-004 are fixed and deployed in PR #9 (`abc64db`). F-005 remains unresolved; its proposed email flow is on hold because registered email addresses are incorrect, as confirmed by Naveen.** The descriptions and old line numbers below document the original review, rather than current export behavior.

Both export endpoints now share `services/data_exports.py`: 17 approved tables, explicit safe columns, written ownership filters, fresh active-admin/membership checks, formula-safe cells and mandatory audit logging. Staff/support sessions, unresolved or fallback tenants, unknown tables and mismatched tenant sessions receive no export. See [07 · Release evidence](07-implementation-status.md).

| ID | Severity | Finding | Status |
|---|---|---|---|
| F-001 | **CRITICAL** | "Export all tables" exports every institute's rows for tables it can't filter, including platform-owner password hashes | Fixed and production-verified 2026-12-25 · PR #9 · allow-list and tenant ownership filters |
| F-002 | HIGH | Both export features include password hashes and public document tokens for the admin's own institute | Fixed and production-verified 2026-12-25 · explicit safe columns |
| F-003 | MEDIUM | Exported CSV and Excel cells aren't protected against formula injection | Fixed and production-verified 2026-12-25 · CSV/Excel cell escaping |
| F-004 | MEDIUM (to verify) | Exports fall back to institute 1 (Global IT) when the current institute can't be resolved | Fixed and verified 2026-12-25 · unresolved/fallback and mismatched tenants refused |
| F-005 | HIGH (to verify) | A student's portal password is their student code until they first log in, so anyone who knows the code can take over the account | Blocked / on hold · incorrect registered emails · no implementation approved |

**Original review context:** all findings are from code at commit `b50fe4f` (2026-12-10) on `main`. **Checked again on 11 Dec 2026:** the same functions exist on the branch that appears to run in production (`codex/final-exam-improvement`, see item 05), so the findings still apply. Line numbers refer to `main`. The table lists were verified against the production schema on 11 Dec.

---

## F-001 · CRITICAL · Cross-institute data export, including platform-owner password hashes

**Where:** `modules/import_export/routes.py`: `get_all_tables_data()` lines 19–123, route `GET /import-export/export/all-tables` lines 187–226.

**What's wrong:**
- The route lists **every table** in the database (`SHOW TABLES`, line 32) and exports each one with `SELECT * FROM \`{table_name}\` {where_clause}` (line 86).
- The filter is guessed per table (lines 56–84): `institute_id` column, a few hard-coded join rules, or a `branch_id` column. **When nothing matches, `where_clause` stays empty and the whole table is exported**, every institute's rows.
- From the code, about **45 tables** fall through. The ones with sensitive data:

  | Table | What leaks |
  |---|---|
  | `platform_accounts` | **platform-owner usernames and password hashes** |
  | `certificates`, `certificate_audit_logs` | every institute's certificates (student names, courses), audit IP addresses |
  | `lms_final_exam_applications` / `_attempts` | applicants' verified names and phones, results |
  | `company_profile` | every institute's contact details |
  | `cashfree_payment_link_orders` | payment-link orders of every institute |
  | `lms_*` (about 25 tables), `notification_targets`, `subscription_plans` | other institutes' course content, progress and settings |

- Every column is exported (`SELECT *`), so tables that *are* filtered also include secrets (see F-002).
- The route only needs `admin_required` (institute role `admin`). **Any institute admin, including a future franchise admin, can download this.** At Global IT, every staff member with the admin role can download the platform-owner password hash today.
- The export isn't recorded in the activity log, so there's no record of who has downloaded it.

**Risk:** failures 1, 2 and 4 in the security skill: one institute seeing another's data, personal data leaking, and an admin (platform-owner) account being taken over by offline password cracking.

**Recommended actions (Naveen decides, the Flask team carries them out):**
1. **Now:** the Flask team fixes it (FLASK-FIX-001). If a full release can't happen within two working days, ship step 1 alone: switch the route off.
2. **Check whether it has been used:** search Cloud Run request logs for `GET /import-export/export/all-tables` (and `/reports/export/users`, `/reports/export/students`) over the log retention period, noting who and when.
3. **After the fix:** rotate the platform-owner password(s), and the passwords of anyone whose hash was downloaded by someone else. This is a credential change, so Naveen does it or approves it.
4. If the logs show a download by anyone other than Naveen, treat it as a **suspected breach**: stop and decide on next steps with legal advice (DPDP).

**How the new ERP avoids it (for information):** no "dump the table" feature. Exports cover specific registers with fixed columns, and tenancy is automatic and fails closed (`global-it-erp-legacy-lessons` §3, `global-it-erp-security` §1, §4).

## F-002 · HIGH · Password hashes and document tokens in same-institute exports

**Where:**
- `modules/import_export/routes.py` line 86 (`SELECT *`).
- `modules/reports/routes.py`, `export_csv()` from line 1485, route `GET /reports/export/<table_name>`: `SELECT * FROM users …` (line 1520), `SELECT * FROM {tbl} WHERE institute_id = ?` for `students`, `invoices`, `receipts` (line 1514).

**What's wrong:** the exports include `users.password_hash`, `students.password_hash` (student portal), and `invoices.sms_token` / `receipts.sms_token`. Those tokens are the secret part of the public PDF download links (`/billing/invoice/download/<token>`). Anyone holding the export can crack weak passwords offline, or open any student's bill or receipt without logging in.

**How the new ERP avoids it (for information):** explicit column lists for every export. Secrets are never selected.

## F-003 · MEDIUM · Formula injection in exports

**Where:** both export routes write cell values as they are (`create_excel_workbook()` line 162, `csv.writer` in `export_csv()`).

**What's wrong:** a lead or student name such as `=HYPERLINK(...)` (for example from the public enquiry form) becomes a live formula when staff open the file in Excel.

**How the new ERP avoids it (for information):** prefixing `'` to any cell starting with `=`, `+`, `-` or `@` (`global-it-erp-security` §4).

## F-004 · MEDIUM (to verify) · Fallback to institute 1

**Where:** `get_current_institute_id(default=1)`: `import_export/routes.py` line 196, `reports/routes.py` line 1511.

**What's wrong:** if the current institute can't be resolved, both exports use institute 1 (Global IT) instead of refusing. Whether that can happen for a logged-in admin of another institute depends on `services/tenant_context.py`. Verify this while fixing.

**How the new ERP avoids it (for information):** no default institute. Requests without a resolved institute are refused (ADR-0007).

---

## F-005 · HIGH (to verify) · Student portal password defaults to the student code

**Decision · 25 December 2026:** Naveen confirmed that the database contains incorrect student email addresses and instructed the team **not to implement the proposed email activation/reset flow now**. No contact-data audit was performed to determine how many addresses are affected. Sending recovery links to the existing addresses is not approved.

F-005 is **unresolved**, not fixed or accepted as safe. Before implementation resumes, agree how registered contact details will be corrected and verified, or approve an alternative independently verified recovery channel. Phone/WhatsApp ownership has not been established as a substitute. Naveen will communicate this blocker to the [Django project](https://github.com/Global-IT-Education-2026/global-it-erp); no cross-repository message or issue has been posted by this task.

Only the branch and read-only flow inspection were completed before the hold. No application changes, migrations, production changes, activation emails or implementation PR were created. The original findings and suggested remedy below remain context, not an approved implementation plan.

**Where:** `modules/billing/routes.py`
- `toggle_portal` (line 653): enabling portal access sets the password to `student_code` (around line 674) and shows it in the success message (line 683).
- the auto-enable helper (around line 304) does the same.
- `reset_portal_password` (line 690) resets the password to `student_code`.

`modules/students/routes.py` `_is_default_student_password` (line 169) then forces a password change after login.

**What's wrong:** until the student first logs in, the password is the student code. The code appears on receipts, ID cards and lists. Whoever logs in first with it sets the new password and owns the account. That could be a classmate, or anyone holding a receipt. The forced change protects the account only after the real student has logged in. A "reset" puts the account back into the guessable state. The portal shows the student's personal and fee details. Login is rate-limited (`public_auth_limit`), so this is a targeted takeover, not mass guessing.

**To verify:**
- the student code format (is it sequential?)
- how many students have `portal_enabled = 1` and still have the default password. Count them with `_is_default_student_password` logic in a one-off read-only script. Report the count only.

**Suggested fix (your design):**
- Don't set a usable password when portal access is enabled or reset. Send a single-use activation link or OTP to the student's registered phone or email instead, valid for 24 hours.
- Until then, existing accounts still on the default password should require that OTP before the forced change.
- Never show a password in a message.

**How the new ERP avoids it (for information):** no default or derived passwords. Accounts are activated by a single-use link or OTP. Django won't import a Flask hash for a student still on the default password (ADR-0014).

