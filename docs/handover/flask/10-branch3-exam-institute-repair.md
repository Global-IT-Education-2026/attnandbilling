# Branch 3 exam institute repair review

**Date:** 28 December 2026. **Branch:** codex/branch3-exam-institute-repair.
**Base main:** 4c9ab08 (merged PR #15). **Status:** applied and tested locally only; proposed for review. Production is not repaired or deployed. F-005 remains on hold.

## Approved correction

Branch 3 is Samruddi PU and Degree college Hoskote, owned by Institute 2. The approved records are 60 applications and 53 attempts across 60 students, all for program 26. Their existing student/program/parent relationships already belong to that institute and branch; only their institute stamps were 1.

The frozen scope is **ops/data/branch3_exam_institute_repair.json**. It records approved internal record/parent IDs, not names, contacts, answers or scores. Its provenance is the supplied 28_12_2026.sql, SHA-256 0b5ce573d9b7a80705947bedf07f7050d670a0516948bccffa5ed5285629fee5. These IDs must not be expanded silently to include later mismatches.

| Table | Updated rows | Changed field | Old | New |
|---|---:|---|---:|---:|
| lms_final_exam_applications | 60 | institute_id | 1 | 2 |
| lms_final_exam_attempts | 53 | institute_id | 1 | 2 |

No student, branch, program, course or application IDs were reassigned. Scores, answers, statuses, dates, names, phone/DOB verification fields, marks, certificates and all other columns remain unchanged. There is no data-generation, approval, rescheduling or certificate-issuance step.

## Explicit local-only operator tool

**ops/repair_branch3_exam_institutes.py** is a standalone operator command, not a migration/startup hook. It imports no application configuration, reads no repo dotenv file and defaults to a dry run. It is not invoked by merging, deploying or starting the application.

Its CLI accepts only loopback/the known local Docker database host and dedicated **erp_exam_repair_** schemas. Writes require a matching server UUID and explicit apply/rollback mode. **The production database name/host are refused.** Future production execution requires a separate approved plan and fresh audit, not removing these checks casually.

The local operator had SELECT and UPDATE(institute_id) grants on the two exam tables only for writes. It did not have permission to update scores, statuses or other application columns.

## Transaction and refusal guards

1. Load exactly 60 unique application IDs and 53 unique attempt IDs; validate frozen attempt/application parentage.
2. Require a fresh connection and transactional storage. Verify Branch 3 / Institute 2, every student, program and parent course, and each frozen record's IDs and parent links.
3. Lock ownership/dependency rows for shared reading and approved exam rows exclusively. Refuse a changed mismatch set, missing records, unexpected/null stamps, mixed repaired/unrepaired state, new staff marks or associated certificates.
4. Before any update, write an exclusive, private full-row backup outside the repository. Bind it to the manifest digest and database/server identity. Never overwrite a prior backup.
5. Update only institute_id, by frozen primary key and expected old stamp, in one transaction. Require exactly one affected row per update.
6. Compare every selected row/column with its preimage, permitting only institute_id 1 to 2. Recheck ownership and mismatch counts before commit. Any failure rolls back all changes.
7. A fully repaired state is an idempotent no-op. It does not create or overwrite another backup.

An explicit local rollback is also provided. It requires the same manifest and database identity, the complete repaired state, no new marks/certificates and unchanged non-institute values. It reverses only those 113 stamps. A changed score or other drift refuses rollback rather than overwriting later work. Rollback was tested with synthetic databases; the repaired dump copy was left at Institute 2.

Backups contain private exam row data. Keep them outside Git and do not attach them to the PR. The committed files contain no backup, credentials, SQL dump or personal response data.

## Local execution evidence

The original dump was restored afresh into **erp_exam_repair_local** and **erp_exam_repair_meta_local** on Docker MySQL 8.0.46. The original dump, previous test schemas and existing ERP containers were not modified.

- Dry run: 60 applications / 53 attempts identified; zero writes or backup creation.
- Apply: exactly 113 institute_id values changed using the column-restricted account; private backup saved and checksum verified.
- Rerun: already repaired, zero writes; original backup retained.
- Complete comparison: **155 tables / 278,094 rows**. Both exam tables changed exactly as listed above; **153 other tables unchanged**. No schema, row-count, insertion or deletion changes.
- All non-institute exam fields and every unapproved exam row were fingerprinted before/after and unchanged.
- HTTP verification did not alter the repaired data. Batch/attendance pages with expiry housekeeping were deliberately not exercised by this narrowly scoped repair test.
- No marks, certificates, notifications, policies, leave balances, contact details or passwords were generated or changed.

Local accounts/grants were created in MySQL system privilege tables for the lab. Those infrastructure changes are outside the 155 restored application tables.

## Verification

- **39 tests passed** across disposable SQLite and MySQL 9.4.0, covering dry-run, exact scope, repeat no-op, rollback, ownership/parent drift, missing/mixed records, new dependents, backup refusal, caller transaction preservation and SQL failure after application updates. The latter confirms all prior updates roll back on an attempt failure.
- Actual supplied-dump repair and application verification used MySQL **8.0.46**, separately from the synthetic unit-test engine.
- **53 repaired result pages** rendered successfully for Institute 2.
- **53 corresponding Institute 1 requests** were rejected/redirected without exposing the results.
- CCBA workbook contained **exactly the 53 approved attempt IDs**.
- Remaining Branch 3 application/attempt institute mismatches: **0 / 0** in this local copy.
- Existing staff grading/certificate policy remains in force. Visibility is restored; marks and certificates are not invented to make students eligible.
- No production connection, production repair, deployment, new scheduled job, portal activation/reset or recovery message was performed.

Reproduce automated checks with:

    ERP_RUN_MYSQL_TESTS=1 python -m pytest tests/test_branch3_exam_institute_repair.py -q

On Windows set ERP_RUN_MYSQL_TESTS in the process environment first. The fixture uses disposable databases; it does not load the private dump or existing ERP database.

For the operator command, configure EXAM_REPAIR_MYSQL_PASSWORD outside the repository, use the dedicated local host/schema/user, and inspect the default dry-run output. Only then add **--apply --expect-server-uuid UUID --backup /private/path/before.json**. The backup directory must exist outside the checkout. **--rollback BACKUP** is an explicit, separate local operation with the same target identity requirement.

## Release boundary

This PR is a reviewed repair artifact and local validation, not proof that the current production mismatch set is still 60/53. Production may have changed since the dump. A later production task must refresh the audit, ownership and dependency checks, reconcile any new records, verify backup/recovery readiness, and obtain explicit authorization for the production target. No production work is implied by merging this PR.

F-005 stays on hold. No login, activation/reset, grading, finance, attendance or other runtime workflow code is changed.
