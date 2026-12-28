# Flask handover · Implementation status

**Updated:** 28 December 2026. This record preserves release history and the item 05 billing/production-feature reviews.

## Status by item

| Item | Status | Delivered or remaining work |
|---|---|---|
| F-001: cross-institute exports | Deployed and verified | Fixed 17-table scope, explicit ownership filters, system/global tables denied |
| F-002: credentials in exports | Deployed and verified | Explicit safe fields for both formats; no passwords, document tokens, secrets, OTPs or payment-session fields |
| F-003: formula injection | Deployed and verified | Shared text escaping in CSV/Excel; numeric amounts retain their type |
| F-004: institute fallback | Deployed and verified | Fallback/unresolved tenants and mismatched sessions receive no export |
| Export authorization and audit | Deployed and verified | Fresh active-admin/membership checks; staff/support denied; mandatory audit insert |
| Item 06 §2.6: gender | Deployed and verified | New choice in student/lead forms and import workbook; selected values preserved |
| F-005: safe portal activation/reset | Blocked / on hold; unresolved | Incorrect registered emails confirmed by Naveen; no implementation approved pending verified contact data or an agreed alternative channel |
| Historical export access / credential rotation | Open | The release did not investigate historical access or rotate credentials |
| Item 03: April Head Office lock | Open | Write blocking, payment/reminder changes, portal links and acceptance remain outstanding |
| Item 04: one-way copy | Open | Mappings, supported side effects, grants, sync, daily comparison and staging acceptance remain outstanding |
| Item 05: deployed code/schema | PR #14/#15 merged; Branch 3 institute repair proposed and tested locally; not deployed | [08](08-item05-billing-reconciliation.md) records billing; [09](09-production-feature-reconciliation.md) records feature provenance and expiry effects; [10](10-branch3-exam-institute-repair.md) records the approved local exam-stamp repair and production boundary |
| Other item 06 intake decisions | Open | Labels/mappings, blanks across every output, lead conversion and admissions semantics remain outstanding |

## F-005 decision · 25 December 2026

Naveen confirmed that existing student email addresses in the database are incorrect and instructed the team **not to implement the proposed email-based portal activation/password reset flow now**. This is a user-reported data-quality blocker; no database audit or affected-account count was performed.

- Latest `main` was pulled and branch `codex/f005-safe-portal-access` was created. The existing flows were inspected read-only.
- No application implementation, migration, production change, recovery message or implementation PR was created. This update records the decision in documentation only.
- F-005 remains unresolved. Email recovery cannot be treated as ready, and phone/WhatsApp ownership must not be assumed correct as a fallback.
- Resume only after registered contacts are corrected and verified, or an alternative independently verified recovery channel is agreed, followed by Naveen's approval of a revised implementation plan.
- Naveen will communicate the blocker in [Global-IT-Education-2026/global-it-erp](https://github.com/Global-IT-Education-2026/global-it-erp). This task has not posted an issue, comment or change there.
- Django-side portal activation remains blocked pending a safe agreed flow. No implementation or release date is committed.

## Current baseline and item 05 review

The audited production revision is now `global-it-erp-production-postal-pr12-9caf7d9`, image digest `sha256:1c698e93b8240c8c6608118ae7ca6e0e1f46e9d03040537b8b29e10daa1e0b6f`. PIN lookup and its header compatibility fix were deployed through the PR #12/#13 work. Main at the start of this audit is `257f78a`.

The new `codex/item05-billing-reconciliation` branch proposes billing ownership/branch fixes and preservation of the deployed booking/payment UI. It is not deployed and does not close all production-source gaps. See [08](08-item05-billing-reconciliation.md) for the evidence, finance/admissions answers and deferred work. F-005 remains on hold.

## Historical PR #9 release evidence

- Repository: [Global-IT-Education-2026/attnandbilling](https://github.com/Global-IT-Education-2026/attnandbilling).
- Pull request: [#9](https://github.com/Global-IT-Education-2026/attnandbilling/pull/9), merged to `main` as `abc64dbe16b3746ef3d82745671a4924a138a7d6`.
- Cloud Run: project `global-it-edu-app`, region `asia-south1`, service `global-it-erp-production`.
- Serving revision at release verification: `global-it-erp-production-handover-pr9-abc64db`, 100% traffic.
- Immutable image: `asia-south1-docker.pkg.dev/global-it-edu-app/cloud-run-source-deploy/global-it-erp-production@sha256:5daf30b065c34a5f2a14f193fd6bebeb5271774b9980c46d3e536c5ca87198a4`.
- Successful build: `9fba7ceb-8d11-4b0e-8686-0c7f70d967f7`.
- Successful production verification: `handover-release-verification-n2szs` (unscheduled job execution).
- Previous serving revision retained: `global-it-erp-production-cert-pr8-26e9be6`.

The image applies reviewed changes to the previous pinned production image with before/after hash checks, preserving production-only features. This does not close the broader source reconciliation request. No schema migration was needed. Runtime settings, secret references, networking and existing schedules were preserved. Rolling back to the previous revision would remove the new export protections.

## Implementation references

- `services/data_exports.py`: fixed tables/columns, tenant filters, authorization, cell escaping and audit insert.
- `modules/import_export/routes.py`: protected Excel route and workbook generation.
- `modules/reports/routes.py`: protected CSV route and student import validation.
- `templates/import_export/dashboard.html`: institute-specific export wording.
- `templates/reports/dashboard.html`: raw activity-log CSV link removed.
- `modules/leads/routes.py` and `templates/billing/student_form.html`: four gender choices.

## Validation completed

1. **Before merge:** 86 relevant tests passed across export, gender and accuracy coverage, including disposable MySQL validation.
2. **Production image:** 83 tests passed; one MySQL integration test skipped because that build container did not run the disposable MySQL server. MySQL validation passed before merge.
3. **Live database:** all 17 CSV exports and all 17 Excel sheets for each of institutes 1 and 2 were compared with independent read-only ownership queries. No foreign-institute record IDs or forbidden credential headers were present. Workbook cells contained no executable formulas.
4. **Negative authorization:** staff, a staff identity claiming an admin role, support, mismatched tenants, unresolved hosts, anonymous requests and unknown/system table names received no download.
5. **Audit:** 18 successful exports per institute created 36 normal export audit records. Payloads stayed in verification-process memory; no test student or employee records were inserted or changed.
6. **Gender:** actual student/lead forms and import validation passed for both institutes. Rendering tests checked selection preservation without changing a production student's gender.
7. **Public checks after promotion:** `www.globaliterp.com` and `demo.globaliterp.com` passed certificate validation, HTTPS redirection, health and login checks. Both export endpoints returned HTTP 403 to anonymous requests. No application errors were found in the new revision during release checks.

Relevant tests: `tests/test_safe_data_exports.py`, `tests/test_handover_gender_options.py`, `tests/test_expense_report_export.py`, `tests/test_receipt_report_export.py`, `tests/test_invoice_report_export.py`, and the all-tables export cases in `tests/test_erp_accuracy.py`.

## Local VS Code repair (separate from the ERP release)

On 25 December, VS Code failed with `missing config value GIT_CONFIG_VALUE_0` after inheriting incomplete temporary Codex Git overrides. A persistent local Git launcher removes Codex Sites overrides from Source Control's child environment; new integrated terminals unset `GIT_CONFIG_COUNT`. A launch with the reproduced bad environment successfully scanned the repository and ran fetch/status.

This workstation-only setup lives under `%LOCALAPPDATA%/Programs/CodexVSCodeGitGuard`, with source, executable, settings backup and undo instructions. VS Code user settings select its executable through `git.path` and configure `terminal.integrated.env.windows`. These workstation files are not part of the ERP repository or production release. System Git configuration and Codex's own environment are unchanged.

## Next review

F-005 implementation is on hold pending the contact-data/channel decision above. Choose other work from the open items; do not resume the paused email flow without a revised approved plan. The April lock and copy are not enabled, and this Flask release did not change Django's gender feature setting. Original dates remain planning requirements rather than newly accepted commitments.
