# Branch 3 production exam repair completion & next handover

**Date:** 28 December 2026. **Baseline `main`:** `67fc995` (PR #19 merged).
**Status:** **Branch 3 production data repair COMPLETE and verified.** Web rollout, fee-reminder SMS fix, and F-005 remain separate items.

---

## What was completed on 28 December 2026

### Pull requests merged to `main`
- **PR #15** (`4c9ab08`): Production exam, Meta routing, and academy-day reconciliation.
- **PR #16** (`7114b96`): Guarded local-only Branch 3 exam institute repair CLI and frozen manifest (`ops/data/branch3_exam_institute_repair.json`).
- **PR #17** (`ea8e837`): Production exam audit, handover documents (`11`–`13`).
- **PR #18** (`426b4a6`): Production repair runner (`ops/repair_branch3_exam_production.py`), CRM/dashboard/reports tenant reconciliation, pre-freeze schema/index/EXPLAIN checks, and preparation runbook (`14`).
- **PR #19** (`67fc995`): Added `--ip-type {private,public}` (default `private`) to the production runner for Cloud SQL Connector mTLS routing, plus standalone manual DDL (`migrations/20261228_branch3_exam_repair_indexes.sql`).

### Local dump rehearsal (`instance/28_12_2026.sql`)
- Verified dump SHA-256: `0b5ce573d9b7a80705947bedf07f7050d670a0516948bccffa5ed5285629fee5` (gitignored, never committed).
- Restored into disposable local MySQL **8.0.46**: dry run caught both missing leading indexes; after adding them, exact apply changed **113 `institute_id` values (`1 -> 2`)**, repeat apply was a no-op, **155 tables / 278,094 rows** matched elsewhere, **53/53** Institute 2 reads returned HTTP 200, **53/53** Institute 1 reads were denied, CCBA workbook had **exact 53 approved attempt IDs**, and guarded inverse rollback matched baseline.

### Production execution record (verified live)
All steps ran via Google Cloud Shell using Cloud SQL Python Connector (`IPTypes.PUBLIC`, encrypted mTLS) against `global-it-edu-app:asia-south1:global-it-erp-production-db` / `global_it_erp_production` (`8.0.46-google`, UUID `edbda68e-900f-11f1-b71b-42010a400006`).

| Step | Verified Record |
|---|---|
| Pre-repair read-only check | Exact 60 `APPROVED` apps (`institute_id=1`) + 53 attempts (`institute_id=1`), 0 staff marks, 0 certificates, 0 triggers (`HAS_TRIGGER_PRIV: True`), 0 cascading FKs. One newer `PENDING` app (`id=126`, `course_id=26`) already correctly stamped `institute_id=2`. Both lookup indexes confirmed missing live. |
| On-demand Cloud SQL backup | ID **`1798465990033`**, started `2026-12-28T13:53:10.033+00:00`, status **`SUCCESSFUL`**. |
| Additive online indexes | Added via `ALGORITHM=INPLACE, LOCK=NONE` (`lock_wait_timeout=10`): `ix_exam_staff_marks_attempt_id` on `lms_final_exam_staff_marks(attempt_id)` and `ix_certificates_student_id` on `certificates(student_id)`. Both confirmed visible, `SEQ_IN_INDEX=1`, `EXPLAIN` `type=ref`, `rows=1`, `Using index`. |
| Maintenance freeze | Paused `automatic-certificates-hourly` (0 running executions); set `global-it-erp-production` ingress to `internal` (closing direct URL and all 38 tagged URLs). |
| Dry run & apply | Canonical manifest SHA-256 `619578423310f1c68232f5e33e08c0eccb6420a115233b934145819b0d6cb45b`. Freeze attestation SHA-256 `c3362d18db4d689ba8f70716d808c244afb19a1d979e60909d532394ff06b032`. Dry run returned `pending` (`changed_fields: 0`); `--apply` committed **`changed_fields: 113`** (`state: already_repaired`). |
| Encrypted before-image | Saved outside Git in Cloud Shell (`~/exam-repair-private-20261228/before-branch3-20261228.fernet`, key stored separately in `~/exam-repair-private-20261228-key/backup.key`). SHA-256: **`42e6aa75f0b04a7edbb1d1ffd2aa56b994bd67541beb6a05125169be8a19ade5`**. |
| Post-repair verification | `BRANCH3_APPS`: `61` rows, **all `institute_id=2`** (60 repaired + `id=126` untouched as `PENDING`). `BRANCH3_ATTEMPTS`: `53` rows, **all `institute_id=2`**. **0 / 0 mismatches remaining.** |
| Reopen & cleanup | Cloud Run ingress restored to **`all`**; `automatic-certificates-hourly` resumed to **`ENABLED`**. Temporary `/tmp/attnandbilling-repair` deleted. Total freeze window: **~2 minutes**. |

### Key cloud & job findings retained
- **Web service still serves previous revision:** `global-it-erp-production-postal-pr12-9caf7d9` (PR #15–#19 web changes are merged on `main`, **not yet deployed**).
- **Ingress inventory:** `ingress: all`, 0 regional domain mappings, **38 tagged revision URLs**.
- **`automatic-certificates`** (`sha256:9c2dd835d6060dcf46c34352b15e7bdc8f081933b64b667b122c2b9b5335e333`): runs `python scripts/auto_generate_certificates.py`, enforces `requires_staff_grading()` manual-only gate for Branch 3, and calls `get_current_institute_id(default=1)` (scans Institute 1 only outside HTTP context).
- **`automatic-fee-reminders`** (`sha256:ab5e19ea10cbf77db2e00c432195b3dfbe28951a8a467677da2d729e047134f1`): failed with `pymysql.err.DataError: (1406, "Data too long for column 'message_text' at row 1")` at `modules/billing/auto_reminders.py` (where `payment_links.append_to_message()` appends a payment link URL before inserting into `reminder_logs.message_text`).
- **F-005 (student portal activation/password reset):** remains **ON HOLD** until registered email addresses are corrected.

---

## Tomorrow's Assigned Tasks for Codex (PRs Only — No Unapproved Production Actions)

### Priority 1 — Fix `automatic-fee-reminders` `message_text` overflow (small draft PR)
1. Inspect `modules/billing/auto_reminders.py` (lines 192–225) and `modules/billing/routes.py` (`reminder_logs` inserts) plus the MySQL column length of `reminder_logs.message_text` (SQLite uses `TEXT` in `db.py:1198`; check `instance/28_12_2026.sql` schema only—do not print personal rows).
2. Propose a clean fix (e.g., widen `reminder_logs.message_text` to `TEXT` via standalone manual migration SQL, **and/or** guard message length cleanly without truncating payment links or breaking SMS delivery—explain trade-offs clearly).
3. Add focused unit/regression tests covering long SMS messages with appended payment links (including strict length check).
4. Open a **draft PR** for PM review. Do **not** execute `automatic-fee-reminders` or alter production.

### Priority 2 — Read-only prep plan for rolling out latest `main` (`67fc995`+)
1. Review the difference between the currently serving revision (`global-it-erp-production-postal-pr12-9caf7d9`) and latest `main` so we can decide whether to deploy the reconciled CRM/dashboard/report/exam/finance code in one clean rollout.
2. Check whether `scripts/auto_generate_certificates.py` (`get_current_institute_id(default=1)`) needs a separate multi-institute improvement PR for non-staff-graded branches in Institutes 2+.
3. Do **not** deploy, update traffic/tags, update job images, touch secrets, or run `scratch/apply_production_migrations_v4.py`.

### Priority 3 — Open handover items (plan check only, no implementation yet)
- Note upcoming January 2027 dates in `README.md` (Items `03`, `04`, `05`, `06` — especially `05` due Fri 8 Jan 2027).
- Keep **F-005** explicitly **ON HOLD** until Naveen approves an alternative verification/recovery flow.

### Operational reminders
- Store the Cloud Shell encrypted backup (`~/exam-repair-private-20261228/before-branch3-20261228.fernet`) and key (`~/exam-repair-private-20261228-key/backup.key`) safely outside Git. Do not copy or commit them.
- Optional local housekeeping: run `git remote set-url origin https://github.com/Global-IT-Education-2026/attnandbilling.git`.
