# Production exam audit and proposed release plan

Prepared 28 December 2026. Status: **review required; do not deploy main unchanged yet.** F-005 student portal activation/password reset remains on hold because registered email addresses are unreliable.

## Audited baseline and boundaries

- Pulled merged main: `7114b96b04e5ff163b3fcd87aeaf03a064247cae` (PR #16). Repository remains clean on main.
- Production database snapshot: **2026-12-28 04:55:25 UTC**, MySQL 8.0.46-google, `global_it_erp_production`. Queries used an explicitly read-only consistent transaction and were rolled back on exit.
- Cloud metadata checked from 04:56 UTC. These are snapshots; repeat all release gates at the maintenance window.
- Serving revision: `global-it-erp-production-postal-pr12-9caf7d9`, 100% traffic.
- Serving image digest: `sha256:1c698e93b8240c8c6608118ae7ca6e0e1f46e9d03040537b8b29e10daa1e0b6f`.
- Source comparison recovered 335 production Python/template/root build files: 310 equal after newline normalization, 25 different. Two of the differences are Python formatting only. No production-only files were found within this inventory. Main also contains additional helpers and tests.
- This is not an installed-package, static-asset, every-cloud-service, or complete business-data audit. Scheduler inventory covers asia-south1. The certificate job's separate image has not had its full source independently compared in this audit; that is a release gate below.
- No production records, schemas, traffic, jobs, schedules, IAM, secrets or configuration were changed. No backup or restore was initiated. No production HTTP probes with possible side effects were run.

## Exam records: confirmed repair scope

| Check | Live result |
|---|---:|
| Applications with wrong institute | 60 |
| Attempts with wrong institute | 53 |
| Current institute on those records | 1 |
| Correct institute from student/program/course ownership | 2 |
| Student branch | 3, Samruddi PU and Degree college Hoskote |
| Affected distinct students | 60 |
| Approved application status | All 60 APPROVED |
| Unexpected or missing IDs versus PR16 manifest | 0 |
| Changed parent relationships versus frozen manifest | 0 |
| Conflicting student/program/course/application ownership | 0 |
| Orphan applications / attempts | 0 / 0 |
| Associated staff-mark rows | 0 |
| Associated certificates | 0 |

The live records still satisfy the approved 60/53 repair predicates at this snapshot. Merging PR16 did not change production data. Both repair tables use InnoDB and have no triggers. Proposed data change remains **only institute_id, 1 to 2, on the exact 113 frozen records**. Preserve scores, answers, dates, statuses, student IDs, program IDs, parent links and every other column. No inferred repairs to other rows.

The PR16 command is intentionally LOCAL-ONLY and rejects production targets. A separately reviewed production entry point is required; do not remove its local safety checks or run a legacy scratch migration script against production.

## Remaining differences from main

Diff direction in the evidence files is main -> production. Hash equality is not the goal: some main changes are deliberate safeguards that must be retained.

| Files / area | Finding and proposed treatment |
|---|---|
| `modules/leads/routes.py`, `modules/leads/services.py` | Production retains explicit branch validation, tenant-constrained joins/direct-ID reads and updates, scoped course choices, and institute stamping on follow-ups that are absent from main. Reconcile these protections in a new PR before full-main release; test crafted cross-institute IDs as well as normal forms. |
| `modules/core/routes.py`, `templates/core/dashboard_new.html`, `templates/base.html` | Production has today metrics and follow-up reminder UI/count behavior. Selectively reconcile functionality; retain main's ledger and access safeguards rather than copying the deployed core file wholesale. |
| `modules/reports/routes.py`, `templates/reports/dashboard.html` | Production includes an attendance-record overview count/presentation with tenant ownership joins. Preserve this during reconciliation and test tenant boundaries. |
| `modules/exams/routes.py`, `services/branch_exam_grading.py`, `services/ccba_marks_workbook.py`, `services/final_exam_schedule.py` | Main adds fresh membership checks, strict parent ownership, explicit institute stamping and scheduling/locking protections. Retain and verify against repaired records; do not overwrite with older deployed implementations. |
| `modules/attendance/routes.py` | Main retains admission guards and scopes expired-batch housekeeping. Retain. Batch-list GET can still write expiry statuses; avoid it in production read-only validation. |
| `modules/billing/routes.py`, `services/invoice_form.py` | Main contains reviewed finance/access/admission and branch filtering differences. Retain, with clone-based workflow rehearsal; this is a broader behavior change than the exam repair. |
| `templates/billing/_invoice_admission_setup.html`, `invoices.html`, `receivables.html`, `receipt_new.html`, `invoice_view.html` | Main retains admission linkage, separate credit/outstanding presentation, collection metadata, correction and CSRF behavior. Rehearse mixed historical/current records rather than reverting to old deployed templates. |
| `modules/baddebt/routes.py`, `templates/baddebt/create.html` | Ledger/correction workflow differences require finance regression checks; preserve the approved main approach. |
| `modules/meta_leads/routes.py` | Main has fresh actor/active-role checks and unavailable-service handling; retain and test Meta routing integration. Preserve existing routing secret references and configuration. |
| `requirements.txt` | Main explicitly adds `reportlab==4.4.9`. Rebuild and test PDF generation and dependency installation; do not assume the existing image's installed packages match its requirements file. |
| `modules/meta_leads/__init__.py`, `services/meta_lead_routes.py` | AST-equal formatting differences; no feature reconciliation needed. |

Full file inventory: `source-summary.json`, `source-differences.json`; bounded per-file evidence in `diffs/`. Additional main-only operational/test scripts are not automatically executed or authorized for production.

## Other release-sensitive findings

- **Certificate job differs from web image.** `automatic-certificates` uses digest `9c2dd835d6060dcf46c34352b15e7bdc8f081933b64b667b122c2b9b5335e333`. Its latest inspected execution succeeded at 04:30 UTC. Hourly scheduler is enabled, minute 0 Asia/Kolkata. Success indicates execution completion, not correctness of grading eligibility or tenant guards. Audit this image's certificate selection/branch manual-mark rules before choosing the replacement job image.
- `automatic-fee-reminders` uses digest `ab5e19ea10cbf77db2e00c432195b3dfbe28951a8a467677da2d729e047134f1`; latest inspected execution **failed** at 03:30 UTC. Root cause is unconfirmed. Review sanitized error logs in the preparation PR/work; do not rerun it to diagnose because it can send notifications. Preserve its existing schedule until an approved change.
- HR accrual job uses digest `053b307893260a90b333d3612a97d8786c40f6085eeaad1121e467d827be9f54`; latest inspected execution succeeded. HR daily schedule remains enabled. No HR policy changes are included.
- Other verification jobs have older images. Do not execute them merely because their names say verification; inspect their write behavior first. The Meta worker is a separate receiver image; do not replace it with the ERP web image.
- Three expired active batches and three active enrollments are pending housekeeping. Do not visit batch-list routes as a supposedly read-only production smoke test.
- Notification startup defaults currently have zero pending NULL-message rows. Recheck before a candidate starts: application startup can write even with zero traffic.
- Production finance already contains 661 invoices, 1,268 receipts, 2 admissions, 2 invoice/admission mappings, 11 collection payments, 11 receipt-detail rows and 11 invoice postings. It is mixed historical/current data, not an empty ledger. No historical backfill is authorized. Rehearse billing against a fresh clone before changing the full web image.
- No visible data lock waits at the snapshot. The single visible transaction can be this audit's own transaction; it is not evidence of an external blocker. Recheck blockers during the window.

## Backup and recovery readiness

Cloud SQL automated backups are enabled, retaining 8 backups; binary logging is enabled with 7-day transaction-log retention in Cloud Storage. Latest inspected successful automated backup: **1798403400000**, started **2026-12-27 21:19:00 UTC**, completed **21:21:02 UTC**. The instance describe response did not provide an earliestRecoveryTime; do not promise a verified recovery timestamp from configuration alone. No restore drill was performed.

Before an approved production write:

1. Create a fresh on-demand backup, wait for successful completion, record backup ID, timestamps, instance identity and retention. This is a future authorized operation, not part of this audit.
2. Verify actual recoverable PITR window and rehearse restoration into a new isolated instance. Disable outbound email/SMS/WhatsApp, payment operations, scheduled workers and portal activation on the rehearsal system before application startup. Record restore duration and validation evidence; RTO/RPO are unproven until then.
3. During the maintenance freeze, export a consistent full-row before-image of the exact 113 records, frozen manifest/hash and server identity into encrypted, access-restricted storage outside Git. Verify readability and rollback predicates. Audit artifacts here contain aggregates/IDs, not a substitute for the full-row rollback backup.
4. Preserve immutable previous web/job image digests, service/job settings, secret references, IAM, traffic/tags and scheduler states in the release record. No secret values in Git or reports.

Cloud SQL PITR creates a **new instance**. Do not plan an in-place point-in-time reversal of the live database. Validate recovered data separately before any approved cutover or targeted restore. See [Cloud SQL PITR](https://docs.cloud.google.com/sql/docs/mysql/backup-recovery/pitr) and [backup restore guidance](https://docs.cloud.google.com/sql/docs/mysql/backup-recovery/restore).

## Proposed preparation PR, before deployment approval

1. Start a new branch from latest main. Reconcile the deployed CRM tenant protections, follow-up reminders and dashboard/report additions listed above. Keep the main finance, exam and access safeguards. Leave F-005 on hold.
2. Add a production-specific, default-dry-run repair runner using the shared validated repair logic. Pin project, SQL instance, database and expected server UUID (`edbda68e-900f-11f1-b71b-42010a400006` at audit), frozen IDs, backup identity and explicit operator acknowledgement. Use a temporary least-privilege identity with SELECT and column-level UPDATE(institute_id) only on the two repair tables. No DDL or broad UPDATE credentials in the repair path.
3. Require exact before-state, parent ownership, no new marks/certificates, transaction locks, affected-row counts 60/53, full-row equality except institute_id, idempotent already-repaired detection and conditional rollback. Abort on new/missing/mixed/conflicting records; do not expand the manifest automatically.
4. Add and test a maintenance mechanism that actually blocks cohort exam scheduling/submission/grading/improvement and certificate issuance across custom domains, direct service and tagged URLs, plus workers. Identify in-flight requests/executions and drain them. No audited production maintenance gate has been established yet; this is a prerequisite, not an assumed switch.
5. Audit certificate-job source and entry point independently. Rehearse web and job together with existing manual marks, improvement attempts, insufficient marks, duplicate prevention and cross-institute denial. Diagnose the fee-reminder failure without sending notifications; separate unrelated changes if necessary.
6. Test on the supplied dump, then a freshly restored production clone: repair dry-run/apply/idempotency/guarded rollback; 53 result reads and 53 wrong-institute denials; workbook membership; scheduling/improvement and certificate eligibility. Rehearse invoice/receipt/admission/credit/receivable/correction/bad-debt workflows against mixed historical data, plus CRM/Meta/report isolation and PDFs. Prior PR16 local tests are supporting evidence, not a fresh rehearsal against this snapshot.
7. Produce a new reviewable PR with test evidence, exact final source commit, intended web and job digests, maintenance procedure and recovery evidence. No deployment, data repair, schema migration or F-005 implementation in that PR's execution phase without the user's subsequent release approval.

## Proposed approved maintenance window

1. Recheck main/reviewed commit, production revision/digests, schema compatibility, repair predicates, current job executions and recoverability. Abort on drift. Explicitly approve any newly required migration separately; the exam ownership correction needs no schema change.
2. Engage tested cohort write freeze, pause certificate scheduling and confirm no running/manual certificate executions or in-flight cohort writes. Keep the freeze until repaired data and the fixed web/job paths are validated. Pause additional workers only if the rehearsal identifies overlap; record and restore prior states.
3. Complete fresh backup and exact-row before-images. Re-run locked assertions; apply the 113 institute_id changes in one transaction. Commit only after all field/count checks pass; otherwise roll back the transaction. Emit a non-sensitive signed-off change report.
4. Build a minimal reviewed runtime context from the final approved commit, excluding .env files, dumps, backups and legacy scratch cloud-migration helpers. Pin the image digest. Preserve runtime account, secrets, Cloud SQL attachment, environment, networking, resources and domains. Do not run scratch/apply_production_migrations_v4.py.
5. Deploy a tagged zero-traffic web candidate after startup-side-effect preflight. Recheck that startup did not unexpectedly modify data/schema. Perform approved read-only authenticated checks; exercise mutating billing, batch expiry, notification and certificate flows on the isolated clone instead. Zero traffic does not isolate its database. Cloud Run supports candidate traffic control and revision rollback: [traffic migration guidance](https://docs.cloud.google.com/run/docs/rollouts-rollbacks-traffic-migration).
6. While certificate scheduling remains paused, update only the reviewed certificate job to its tested immutable image/configuration. Web promotion and job image updates are separate release actions. Leave HR/Meta/unrelated jobs unchanged unless separately reviewed and approved.
7. Promote the candidate only after gates pass. Verify exact corrected counts, intended Institute 2 visibility, Institute 1 denial, no duplicate/misissued certificates, core tenant isolation, CRM/dashboard/report preservation and error rates. Keep the freeze if any check fails.
8. Resume the certificate schedule only after job eligibility is proven and the user-approved plan specifies the first execution. Capture generated/skipped counts and verify no duplicates or inappropriate issuance; then release the cohort freeze. Monitor the first hourly execution and the next relevant daily jobs. Retain rollback artifacts and previous images.

## Rollback decision table

| Failure | Recovery |
|---|---|
| Repair assertions fail before commit | Roll back transaction; no partial repair; preserve evidence and stop. |
| Web candidate fails before promotion | Keep current serving revision, stop candidate access, retain freeze if ownership repair already committed; assess safely before reopening old write paths. |
| New web code fails after promotion | Route traffic back to `global-it-erp-production-postal-pr12-9caf7d9`; restore changed job image/configuration separately while paused. Restore original scheduler states only when safe. Traffic rollback does not undo data. |
| Application problem after correct ownership repair | Prefer retaining correct Institute 2 ownership. Old code may create wrong stamps again, so do not reopen cohort write paths without the tested guard or a forward fix. |
| Explicit decision to undo ownership repair | Use the saved before-images and guarded inverse transaction only if every other field still matches and no new related marks/certificates/dependencies exist. Recheck exact 60/53 scope and require separate approval; never force overwrite post-release activity. |
| New marks/certificates or wider data corruption | Stop affected writes/jobs and plan a forward correction or restore to an isolated new instance. Validate and review targeted recovery; do not overwrite unrelated new financial/student records with a whole-database restore. |

## Review decision

Recommended next action is the preparation PR and isolated restore rehearsal above. **The record repair scope is confirmed; immediate full-main production deployment is not yet recommended** because deployed CRM protections/features remain unreconciled, the certificate job has an independently older image, and recovery/maintenance controls need rehearsal. The fee-reminder failure must be understood or explicitly documented as an unrelated accepted incident before claiming a healthy full release.

Approval of this document alone should specify preparation work versus a later production maintenance window. No production changes have been made by this audit. F-005 stays on hold throughout.
