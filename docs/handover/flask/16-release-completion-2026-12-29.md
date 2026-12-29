# Production release & completion summary · 29 December 2026

**Status:** **COMPLETE and verified live.** All planned December 28–29 ERP fixes and the `main` (`afed3b3`) web rollout are live and browser-verified. **F-005 stays ON HOLD.**

## Completed & Verified Live

| Area | Status | Verified Record |
|---|---|---|
| **Branch 3 exam repair** | **DONE** (28 Dec) | 60 `APPROVED` apps + 53 attempts updated atomically (`institute_id` `1 -> 2`, 113 values). Post-repair: `61` Branch 3 apps (incl. untouched `PENDING` `id=126`) and `53` attempts, all `institute_id=2` (**0 / 0 mismatches**). Cloud SQL backup ID `1798465990033`; encrypted `.fernet` SHA-256 `42e6aa75f0b04a7edbb1d1ffd2aa56b994bd67541beb6a05125169be8a19ade5` (stored outside Git in Cloud Shell). |
| **Exam/certificate lookup indexes** | **DONE** (28 Dec) | Added online (`ALGORITHM=INPLACE, LOCK=NONE`): `ix_exam_staff_marks_attempt_id` on `lms_final_exam_staff_marks(attempt_id)` and `ix_certificates_student_id` on `certificates(student_id)` (visible, `EXPLAIN` `type=ref`, `rows=1`). |
| **Fee-reminder `message_text` overflow (PR #20)** | **DONE** (29 Dec) | PR #20 merged (`afed3b3`). Widened `reminder_logs.message_text` from `varchar(255)` to `text NOT NULL` (`utf8mb4_0900_ai_ci`, `ALGORITHM=COPY, LOCK=SHARED`). Row count preserved: `1058 -> 1058`. No manual SMS rerun performed (next `9:00 AM IST` scheduled run validates live). |
| **Web rollout (`main` `afed3b3`)** | **DONE** (29 Dec) | Built from clean clone (with legacy `scratch/apply_production_migrations_v4.py` and `apply_local_migrations.py` removed from build context). Deployed revision **`global-it-erp-production-release-afed3b3`** pinned to digest **`sha256:5b8c7189e53306d1c118750cb3eb91b4bc85a650fec9863ceed0372a7f470aba`**. Health checks `Ready: True`, `ContainerHealthy: True`, `LOGIN_HTTP=200`, 0 error logs. Previous rollback revision retained: `global-it-erp-production-postal-pr12-9caf7d9`. |
| **Browser smoke checks** | **PASS** (29 Dec) | **Institute 1 (`globaliterp.com/dashboard`):** Today metrics card, sidebar badges, Head Office attendance, `102` students. **Institute 2 (`samruddhi.globaliteducation.com`):** Dashboard strictly isolated (`60` students, `₹1,900` due, zero Inst 1 leakage); monthly attendance summary (`60` students, `77.5%`); **Branch 3 exam result `/applications/61/result`** renders cleanly with full question/answer review. |

## Minor Open / Follow-Up Items (Non-Blocking)
1. **Check tomorrow's `9:00 AM IST` `automatic-fee-reminders` execution** in Cloud Run Jobs to confirm it succeeds with the new `TEXT` column.
2. **Optional future PR — multi-institute `scripts/auto_generate_certificates.py`:** Active branches exist in Institutes `3` (`branch 5`) and `5` (`branch 6`). Currently the cron job defaults to Institute `1` (`default=1`); Branch 3 (Institute `2`) stays manual-only by policy.
3. **Optional UI polish:** Style the dashboard `Today` card to match the `Performance Snapshot` cards below it.
4. **January 2027 Django handover milestones:** Items `03`, `04`, `05` (target Fri 8 Jan 2027), and `06` remain open per `README.md`.
5. **F-005 (student portal activation/password reset):** Remains **ON HOLD** until registered email addresses are corrected.
6. **Optional local cleanup:** Run `git remote set-url origin https://github.com/Global-IT-Education-2026/attnandbilling.git`.
7. **Note on `.dockerignore`:** Consider removing `!scratch/apply_production_migrations_v4.py` from `.dockerignore` in a future cleanup PR so legacy migration scripts are excluded automatically by default.
