# Handover pack for the Flask team

**From:** the Global IT ERP (Django) project · **Sent by:** Naveen Lakshman · **Date:** 11 December 2026
**About:** the live Flask ERP (`naveenlakshman/attnandbilling`), which your team maintains.

The new Django ERP is replacing the Flask ERP module by module. Head Office **billing, students, courses and batches move to Django on 1 April 2027**. The Django project **never changes the Flask repo**: everything that needs a change in Flask is in this pack, for your team to plan, build and release your own way. We supply specifications, acceptance tests and staging data, and we test our side against your staging.

## Flask delivery update · 25 December 2026

**Completed and deployed:** PR [#9](https://github.com/Global-IT-Education-2026/attnandbilling/pull/9), merged as `abc64db`, implements export findings **F-001 through F-004** and **"Prefer not to say"** in the student/lead forms and student import template.

**Blocked / on hold:** F-005 email-based activation/reset. Naveen confirmed that existing registered email addresses are incorrect and instructed the team not to implement this flow now. Contact verification or an alternative recovery channel must be agreed before implementation resumes. Naveen will communicate this dependency to the [Django project](https://github.com/Global-IT-Education-2026/global-it-erp).

**Other open work:** the April Head Office lock; Django-to-Flask copy; remaining intake decisions; and full reconciliation of production-only code with `main`. The dates below remain requested milestones, not newly confirmed commitments.

See [07 · Implementation status and release evidence](07-implementation-status.md) for delivered work, validation and remaining actions. This copy now includes Flask delivery updates alongside the original requirements.

## Item 05 review · 27 December 2026

The first read-only production source/schema comparison is complete. A review branch proposes confirmed billing tenant/branch fixes and carries forward deployed invoice-booking/payment UI. [08 · Billing reconciliation](08-item05-billing-reconciliation.md) records what is addressed and what remains deferred. **No production deployment or migration was performed for this task; F-005 remains on hold.**

## Production feature review · 28 December 2026

PR #14 is merged into main and has not been deployed. [09 · Production feature reconciliation](09-production-feature-reconciliation.md) proposes the deployed exam, Meta routing and academy-day features for review. It records dump-based testing, local expiry-housekeeping effects and existing exam institute-stamp inconsistencies. F-005 remains on hold; no production deployment or data repair is included.

## Branch 3 repair review · 28 December 2026

PR #15 is merged. [10 · Branch 3 exam institute repair](10-branch3-exam-institute-repair.md) records the approved 60-application / 53-attempt institute-only correction, local verification and safeguards. Production remains unchanged; F-005 stays on hold.

## Branch 3 production release & completion · 28 December 2026

PR #16 merged the local repair; PR #17 added handover docs [11](11-production-exam-audit-release-plan.md), [12](12-next-agent-production-exam-handover.md) and [13](13-next-agent-copy-ready-prompt.md); PR #18 added the production runner and [14 · Production exam preparation runbook](14-production-exam-preparation-runbook.md); PR #19 added `--ip-type {private,public}` and the standalone index DDL.

**Completed on 28–29 Dec 2026:** Both lookup indexes were added online, all **113 `institute_id` stamps (`1 -> 2`)** were repaired atomically (`0 / 0` mismatches), `reminder_logs.message_text` was widened to `TEXT NOT NULL` (PR #20, `1058` rows preserved), and `main` (`afed3b3`) was rolled out to `global-it-erp-production-release-afed3b3` with live Institute 1 & Institute 2 browser verification passing. See [15 · Branch 3 repair completion](15-branch3-production-repair-completion.md) and [16 · Release completion · 29 Dec 2026](16-release-completion-2026-12-29.md). **F-005 stays on hold.**

## What we're asking for

| # | Item | Why | Dates we depend on |
|---|---|---|---|
| [01](01-security-findings.md) + [02](02-FLASK-FIX-001-export-allowlist.md) | **Data export F-001–F-004: deployed in PR #9 on 25 Dec. F-005: blocked by incorrect email addresses; implementation on hold.** | Export scope, safe columns, authorization, formula escaping and audit logging are fixed; portal activation is separate | Export release complete · F-005 blocked; revised approach/date to be agreed |
| [03](03-head-office-lock-MIG-07.md) | **Head Office lock from 1 April 2027** | After the cut-over, Head Office edits students, courses and billing only in Django | Agree the spec **by Fri 15 Jan 2027** · on Flask staging **by Fri 26 Feb** · on production, switched off, **by Mon 22 Mar** · activates **Thu 1 Apr 00:00 IST** |
| [04](04-one-way-copy-requirements.md) | **One-way copy from Django into Flask tables** | Flask LMS, student portal, attendance and certificates keep working for Head Office after 1 April | Answers to our questions **by Fri 15 Jan** · staging database access **by Fri 12 Feb** · staging test with your LMS/portal **by Fri 5 Mar** · production access **by Mon 22 Mar** |
| [05](05-production-code-and-schema.md) | **Which code runs in production:** [27 Dec billing review](08-item05-billing-reconciliation.md). Finance/HR migrations now exist on main; full source parity remains open | Billing reconciliation and the 1 April migration must read what Flask really writes | Answers **by Fri 8 Jan 2027**, with the pack acceptance |
| [06](06-student-intake-changes.md) | **New student intake: partially complete; gender option deployed in PR #9.** Which templates print address and parent fields, new labels for new Django-written records only (existing records keep their meaning), blanks for new students, how leads are marked converted, what `course_admissions` means, and a **safe portal activation and reset** (F-005) before Django switches activation on | New Head Office students arrive from Django with a shorter record from 1 April | Answers **by Fri 15 Jan 2027** (with 04) · the safe portal flow: your date, before 1 April |
| 04 §5 | **Notice of schema changes** on the Flask tables we read | Our comparison reports, data migration and copy depend on them | Ongoing, **two weeks' notice** until the last Flask module is retired |

**Please confirm by Fri 8 January 2027** that your team accepts these items and dates, or propose others. The 1 April cut-over has a go/no-go check on **1 March 2027**, and items 03 and 04 are part of it.

## The cut-over in one paragraph
Until 31 March 2027, Flask runs everything as today. On the evening of 31 March, the Django team migrates Head Office students, courses, batches and open balances into Django. From 00:00 IST on 1 April: Head Office (institute 1) editing of students, courses and billing is locked in Flask (item 03). Django issues all new bills, receipts, refunds and credit notes. Django copies new and changed Head Office students, enrolments, courses and batches into the Flask tables, one way only (item 04), so your LMS, portal, attendance and certificates carry on unchanged. A daily report compares the two and flags any difference. Other institutes in Flask are not affected.

## Contacts
- Naveen Lakshman: product owner, approves all dates and decisions.
- Django project: questions through Naveen.
