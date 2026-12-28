# Next agent handover: PR16 production exam repair and release

For a complete prompt to paste into a new AI conversation, use [13-next-agent-copy-ready-prompt.md](13-next-agent-copy-ready-prompt.md). Read the approval boundaries below before continuing.

## Read first: authority and current stopping point

The user merged PR16 and requested an audit of production exam records and differences from main, plus a repair/deployment plan with backups and rollback **for review**. Their latest request is to document this work so another AI agent can finish it. **This is not approval to change production or implement the proposed preparation PR.**

Do not deploy, repair data, run migrations, create cloud backups/restores/users, change traffic/jobs/schedules/IAM/secrets, or execute notification/certificate jobs until the user separately approves the corresponding phase. F-005 student portal activation/password reset remains on hold because database email addresses are wrong. Do not implement it.

Completed: read-only production audit; pull of merged main; detailed review plan. No production changes. No preparation code changes, new branch, commit, push or PR were made during this audit. The user should review the plan next. If asked to continue, distinguish approval for local preparation/code PR from approval for a production maintenance window.

## Workspace and key documents

- Repository: `C:/Users/hello/attnandbilling`.
- GitHub: https://github.com/Global-IT-Education-2026/attnandbilling (verify `git remote -v`; historical conversation also mentions global-it-erp).
- Audited main commit: `7114b96b04e5ff163b3fcd87aeaf03a064247cae` (merged PR16). Last checked: clean on main. Recheck rather than assuming still current.
- Local prior branch `codex/branch3-exam-institute-repair` was left in place. Its remote had been pruned after merge. No branch deletion was requested this turn.
- **Full review plan:** sibling file `11-production-exam-audit-release-plan.md` when reading from docs/handover/flask; original local artifact `REVIEW-PLAN.md` in the evidence directory below.
- Existing repository context: `docs/handover/flask/09-production-feature-reconciliation.md` and `10-branch3-exam-institute-repair.md`.
- Repair implementation: `ops/repair_branch3_exam_institutes.py`; frozen manifest: `ops/data/branch3_exam_institute_repair.json`.
- Evidence directory, LOCAL ONLY:
  `C:/Users/hello/.codex/visualizations/2026/12/01/01a2303c-2a4d-7a60-bdec-1300518aa09c/production-audit-pr16`.

## Confirmed production snapshot, not a perpetual preflight

Database snapshot **2026-12-28 04:55:25 UTC**; Cloud metadata checked from 04:56 UTC.

| Item | Observed |
|---|---|
| Project / region | global-it-edu-app / asia-south1 |
| Cloud Run service | global-it-erp-production |
| Cloud SQL instance / DB | global-it-erp-production-db / global_it_erp_production |
| MySQL | 8.0.46-google |
| Server UUID | edbda68e-900f-11f1-b71b-42010a400006 |
| Serving revision, 100% traffic | global-it-erp-production-postal-pr12-9caf7d9 |
| Serving image digest | sha256:1c698e93b8240c8c6608118ae7ca6e0e1f46e9d03040537b8b29e10daa1e0b6f |
| Registry prefix | asia-south1-docker.pkg.dev/global-it-edu-app/cloud-run-source-deploy/global-it-erp-production |

Exactly **60 applications and 53 attempts** still have institute_id 1; student, program and parent course ownership establish Institute 2 / Branch 3 (Samruddi PU and Degree college Hoskote). All manifest IDs match, with no missing/new IDs or parent drift/conflicts. All 60 applications are APPROVED. There are 60 distinct affected students, zero associated staff marks, zero associated certificates, and zero orphan applications/attempts in the audited checks. Both repair tables are InnoDB with no triggers. Full names, contacts and answers were not collected in the report.

Only proposed data edits: institute_id 1 -> 2 on those exact 113 records. Preserve all other columns. **Merging PR16 did not apply a production repair.** The repair CLI deliberately refuses production targets; never bypass its local-only guard. A separately reviewed target-specific runner is needed.

Additional findings: three expired active batches and three active enrollments await housekeeping. Batch-list GET can write expiry statuses; avoid production batch-list smoke tests. Notification startup can write default settings, although pending NULL-message rows were zero at this snapshot. A zero-traffic candidate shares the production DB and can therefore have startup side effects.

Finance is not empty: 661 invoices, 1,268 receipts, 2 admissions, 2 invoice/admission mappings and 11 each of collection payments, receipt details and invoice postings. Main's ledger/admission/correction behavior must be rehearsed on mixed historical data. Do not automatically backfill history.

## Remaining source reconciliation

Recovered 335 production Python/template/root-build files: 310 normalized-equal, 25 different, including two AST-equal formatting differences. No production-only files in this inventory. This did not prove static-asset or installed-package parity. See full report for all 25 filenames and grouped treatment.

**Must preserve deployed features/protections missing from main:**

- `modules/leads/routes.py` and `modules/leads/services.py`: branch validation, tenant-constrained direct-ID reads/joins/updates, scoped course choices, institute-stamped follow-ups.
- `modules/core/routes.py`, `templates/core/dashboard_new.html`, `templates/base.html`: today metrics and follow-up reminder counts/modal/toast.
- `modules/reports/routes.py`, `templates/reports/dashboard.html`: scoped attendance overview count/presentation.

**Must retain intentional main safeguards:** exam fresh membership/strict parent ownership/explicit institute scheduling and locks; tenant-scoped attendance housekeeping and admission guards; billing authorized branches, ledger, collection metadata, correction/CSRF and admission linkage; Meta fresh actor/active-role checks. Do not copy entire deployed modules over main. Requirements adds reportlab==4.4.9; test PDFs/build.

## Jobs, backup and rollback facts

- `automatic-certificates` is independently pinned to digest `9c2dd835d6060dcf46c34352b15e7bdc8f081933b64b667b122c2b9b5335e333`, not the web digest. Last inspected execution succeeded 04:30 UTC. Hourly schedule enabled, minute 0 Asia/Kolkata. Its image's full source was **not independently audited**; certificate selection/manual-grading/tenant rules remain a release gate. Updating web does not update this job.
- `automatic-fee-reminders` digest `ab5e19ea10cbf77db2e00c432195b3dfbe28951a8a467677da2d729e047134f1`; last inspected execution failed 03:30 UTC. Cause unknown. Diagnose sanitized logs read-only; do not rerun and accidentally send messages.
- `hr-leave-accrual` digest `053b307893260a90b333d3612a97d8786c40f6085eeaad1121e467d827be9f54`; last inspected execution succeeded. Do not change HR policy/job as part of exam repair. Meta worker has a separate receiver image; never replace it with ERP web image.
- Automated backups enabled, retention 8, binary logs enabled, transaction-log retention 7 days. Latest inspected successful backup ID `1798403400000`, completed 2026-12-27 21:21:02 UTC. earliestRecoveryTime was not supplied. Configuration does not prove a tested recovery window. No restore drill performed.
- Plan requires a fresh successful backup, exact 113 full-row before-images outside Git, and an isolated restore rehearsal before production writes. PITR creates a new instance; avoid whole-live-DB rollback that overwrites unrelated later business records.
- Application traffic rollback and data rollback are separate. Prefer keeping corrected ownership on application rollback. Guard any inverse 113-row update against every other field changing and against new marks/certificates/dependencies; otherwise stop and forward-fix/review targeted recovery. Old app paths can create wrong stamps again, so a rollback must retain cohort write protection.

## Next steps once user approves preparation work

1. Read this handover, the full review plan and AGENTS.md/local guidance. Check working tree/remote/main; do not overwrite user documentation edits. Create a new branch for preparation only after authorization.
2. Reconcile deployed CRM/dashboard/report behavior without dropping main's safeguards. Add focused tenant/branch/direct-ID/write tests.
3. Design a default-dry-run production runner with pinned target/server UUID/manifest/backup identity, least-privilege column UPDATE, atomic locking and exact before/after verification, idempotency and guarded rollback. Do not weaken the local CLI guard.
4. Establish and rehearse a maintenance mechanism covering cohort exam scheduling/submission/grading/improvement/certification across custom domains, direct/tagged service URLs, jobs and in-flight requests. There is **no confirmed tested maintenance switch yet**. Do not assume pausing Scheduler blocks manual/in-flight job executions.
5. Independently audit certificate job source/configuration; diagnose fee-reminder failure from sanitized logs. Do not execute jobs for investigation.
6. Rehearse using the supplied SQL dump and a separately approved fresh restored production clone, with outbound communication/payment workers disabled before startup. Test repair apply/idempotency/rollback, 53 result reads/53 cross-institute denials/workbook membership, exam scheduling/improvement and certificate eligibility/duplicates, billing ledger/history, CRM/Meta/report isolation and PDF build.
7. Create a reviewable preparation PR with test results and revised release runbook. Ask for explicit production release approval only after the result is concrete and reviewable. F-005 remains excluded.

Previous local PR16 evidence (not rerun in this audit): 39 SQLite/MySQL repair tests passed; 53 Institute2 result reads and 53 Institute1 denials; workbook membership 53; 155-table/278094-row comparison with 153 other tables unchanged. Supplied dump: `instance/28_12_2026.sql`, SHA256 `0b5ce573d9b7a80705947bedf07f7050d670a0516948bccffa5ed5285629fee5`. Consult existing handover/test files for exact reproducible commands; do not treat old tests as a fresh production rehearsal.

## Continuing from GitHub without local audit artifacts

The two handover documents in this PR contain the aggregate findings and proposed plan needed for review. The evidence directory and audit scripts listed below exist only on the original computer and are not included in GitHub. A new agent must not assume those files are available or treat their absence as permission to skip live preflight. Use the versioned repair manifest and existing repository helpers to reconstruct an explicitly read-only audit after obtaining appropriate access; inspect all helper behavior before invoking it. Preserve new evidence outside Git and report missing access rather than guessing current production state.

## Evidence map and safe refresh

| Local artifact | Purpose |
|---|---|
| REVIEW-PLAN.md | Full proposed repair, backup, release gates and rollback decision table |
| production-exam-audit.json | Aggregate live DB findings, identity and snapshot timestamp |
| exam-candidates-private.json | Numeric candidate IDs/relationships/status/dates; keep local and out of Git |
| cloud-metadata.json | Sanitized service, backup, job and regional scheduler metadata; no secret values |
| deployment.json | Pinned serving revision/image |
| source-summary.json, source-differences.json | File/function-level delta inventory |
| source-manifest.json, production-source/, diffs/ | Recovered deployed source and per-file comparisons; do not bulk commit |
| skipped-layers.json | Source extraction limitations |
| audit_exam_records.py | Read-only consistent transaction audit; writes local evidence only |
| audit_cloud_metadata.py | Cloud metadata reads and local sanitized evidence |
| inventory.py, summarize_source.py | Registry source extraction and local diff summary |

Read scripts before reusing them. They import `ops.cashfree_production_release.py` for credentials/proxy/read helpers. `database_connection()` reads a Secret Manager reference, starts a local loopback Cloud SQL Auth Proxy, and connects; never print secret values or invoke deploy/store_secrets helpers. The exam script explicitly sets TRANSACTION READ ONLY, a 10-second statement timeout and a consistent snapshot, then rolls back. Refresh into a timestamped copy of the evidence directory to preserve original evidence and adjust hard-coded output paths as needed. No broad application import or arbitrary verification-job execution for a read-only audit.

Never use `scratch/apply_production_migrations_v4.py` or helpers that invoke it: it has legacy cloud-targeting/credential risks. Build only a reviewed minimal runtime context excluding secrets, dumps and scratch migration helpers. Do not expose credentials while inspecting it.

Official recovery/release references are linked in the full plan. All audited state can drift; recheck exact candidates, parents, marks/certificates, job activity, serving image, backup availability and startup behavior at an approved release window. Stop on drift instead of broadening scope.

## Suggested first message to the next agent

"Read docs/handover/flask/12-next-agent-production-exam-handover.md and 11-production-exam-audit-release-plan.md. PR16 is merged, but production still has the exact 60/53 institute mismatches. Audit and plan only are complete; production is unchanged and F-005 is on hold. Explain the preparation PR scope for approval before implementing. Do not deploy or repair production without a separate explicit release approval."
