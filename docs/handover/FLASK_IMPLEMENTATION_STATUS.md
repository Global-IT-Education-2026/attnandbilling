# Flask handover: first implementation PR

The seven files under `flask/` were copied unchanged from
`Global-IT-Education-2026/global-it-erp` at commit
`0275a8cdf008161d99933dbff8d328052023cc54`.

The owner selected **export security and the “Prefer not to say” gender option**
for this PR. Copying the remaining specifications does not activate a cut-over,
accept dates on another team's behalf, grant database access, or deploy changes.

## Implemented

- **FLASK-FIX-001 / F-001–F-004:** the existing Excel download and
  `/reports/export/<table_name>` use one fixed, 17-table business-data allow-list.
  Columns are explicit. Schema metadata only omits unavailable legacy fields;
  it never adds a new column to an export or guesses a tenant relationship.
- Both downloads require a resolved matching institute and a fresh, active
  institute-admin account and membership. Staff, platform-support sessions,
  revoked accounts and unresolved/compatibility-fallback tenants are refused.
- Child rows are filtered through their owning student, invoice, lead or branch,
  including inconsistent cross-institute relationship cases. Platform, system,
  raw ledger and unknown tables are not in the business export.
- Passwords, password-change metadata, tokens, OTP fields, payment-session IDs
  and secret references are not selected. Future columns are excluded by default.
- CSV and Excel neutralize spreadsheet formula text. Numeric financial values
  remain numeric. Existing invoice write-off totals, receipt ledger details and
  human-readable financial-report names are retained.
- Each completed export preparation records its user, institute, format, table
  list and timestamp. An audit-write failure prevents the download.
- The student edit/registration form, lead forms and student Excel-import
  validation offer **Prefer not to say** and preserve existing gender choices.

## Validation

86 targeted tests passed, including disposable SQLite and MySQL coverage:
every allow-listed table and workbook sheet, foreign and inconsistent child
rows, future secret columns, formula text, revoked access, audit failures,
financial-export regressions, actual form controls and the downloadable
student import workbook.

## Later work, outside the selected first PR

F-005 portal activation/reset, the April Head Office lock, one-way Django copy,
intake provenance/labels and production-source/schema reconciliation remain
separate work. Their specifications are preserved in `flask/`. No schema change,
production release, credential rotation, or external communication is part of
this PR.
