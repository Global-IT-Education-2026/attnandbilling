# Copy-ready prompt for the next AI agent

Copy the following prompt into a new agent conversation. This prompt authorizes an initial read-only review only; implementation and production actions require the approvals stated below.

```text
Continue the production exam repair and release preparation for:
https://github.com/Global-IT-Education-2026/attnandbilling

Start by reviewing PR #17:
https://github.com/Global-IT-Education-2026/attnandbilling/pull/17

Read these documents from that PR:
1. docs/handover/flask/12-next-agent-production-exam-handover.md
2. docs/handover/flask/11-production-exam-audit-release-plan.md
3. The existing handover documents for PR15 reconciliation and PR16 exam repair.

First check whether PR17 is merged. If merged, pull latest main; otherwise read its branch without merging it yourself.

Your initial task is read-only:
- Verify the repository state and relevant project instructions.
- Review the documented production audit and remaining source differences.
- Explain the implementation scope, risks, tests, backup requirements and rollback approach for my approval before making implementation changes.

After I approve preparation work:
- Create a new branch from latest main.
- Reconcile confirmed production-only CRM tenant protections, follow-up reminders and dashboard/report features while preserving main's finance, exam and authorization safeguards.
- Prepare a guarded production-specific repair runner for exactly 60 applications and 53 attempts belonging to Institute 2 / Branch 3. Only institute_id may change from 1 to 2; preserve all other fields.
- Keep the existing local-only repair CLI protections intact.
- Independently audit the certificate job's image and eligibility rules. Investigate the failed fee-reminder job through read-only logs without sending notifications.
- Prepare and test maintenance controls, backup/restore procedures, validation and rollback.
- Test locally using the available SQL dump and, only with separate approval, an isolated restored production clone.
- Update the handover documents and create a PR with test evidence for my review.

Important constraints:
- Keep F-005 student portal activation/password reset ON HOLD because registered email addresses are incorrect.
- PR16 is merged, but its production data repair has NOT been applied.
- Treat documented production findings as a dated snapshot; recheck before any eventual release.
- Local audit artifacts referenced in the documents may not exist on your machine. Do not invent missing evidence.
- Do not deploy, modify production records/schema/configuration, create cloud backups or restores, change traffic, pause/update jobs, or execute certificate/notification jobs without my separate explicit approval.
- Some GET routes and application startup can write to the database. Zero-traffic deployment is not a read-only audit.
- Never expose credentials or commit SQL dumps, private evidence or secrets.
- Do not use legacy scratch production migration scripts.

Complete the approved preparation work and PR first. Production repair and deployment require a later, explicit approval after I review the implementation and release plan.
```
