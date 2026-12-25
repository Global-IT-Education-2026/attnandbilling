# Handover pack for the Flask team

**From:** the Global IT ERP (Django) project · **Sent by:** Naveen Lakshman · **Date:** 11 December 2026
**About:** the live Flask ERP (`naveenlakshman/attnandbilling`), which your team maintains.

The new Django ERP is replacing the Flask ERP module by module. Head Office **billing, students, courses and batches move to Django on 1 April 2027**. The Django project **never changes the Flask repo**: everything that needs a change in Flask is in this pack, for your team to plan, build and release your own way. We supply specifications, acceptance tests and staging data, and we test our side against your staging.

## What we're asking for

| # | Item | Why | Dates we depend on |
|---|---|---|---|
| [01](01-security-findings.md) + [02](02-FLASK-FIX-001-export-allowlist.md) | **Security fix: data export** (F-001 CRITICAL to F-004). **Added 11 Dec: F-005** (student default password, HIGH, to verify), fix on your timeline | Any institute admin can download other institutes' data and the platform-owner password hash | Step 1 (switch off) **within 2 working days** · full fix **within 2 weeks** |
| [03](03-head-office-lock-MIG-07.md) | **Head Office lock from 1 April 2027** | After the cut-over, Head Office edits students, courses and billing only in Django | Agree the spec **by Fri 15 Jan 2027** · on Flask staging **by Fri 26 Feb** · on production, switched off, **by Mon 22 Mar** · activates **Thu 1 Apr 00:00 IST** |
| [04](04-one-way-copy-requirements.md) | **One-way copy from Django into Flask tables** | Flask LMS, student portal, attendance and certificates keep working for Head Office after 1 April | Answers to our questions **by Fri 15 Jan** · staging database access **by Fri 12 Feb** · staging test with your LMS/portal **by Fri 5 Mar** · production access **by Mon 22 Mar** |
| [05](05-production-code-and-schema.md) | **Added 11 Dec: which code runs in production**, and a request to **merge the deployed branch into `main`**. 32 production tables (finance ledger, HR) come from unmerged branches | Billing reconciliation and the 1 April migration must read what Flask really writes | Answers **by Fri 8 Jan 2027**, with the pack acceptance |
| [06](06-student-intake-changes.md) | **Added 13 Dec: new student intake.** Which templates print address and parent fields, new labels for new Django-written records only (existing records keep their meaning), blanks for new students, how leads are marked converted, what `course_admissions` means, and a **safe portal activation and reset** (F-005) before Django switches activation on | New Head Office students arrive from Django with a shorter record from 1 April | Answers **by Fri 15 Jan 2027** (with 04) · the safe portal flow: your date, before 1 April |
| 04 §5 | **Notice of schema changes** on the Flask tables we read | Our comparison reports, data migration and copy depend on them | Ongoing, **two weeks' notice** until the last Flask module is retired |

**Please confirm by Fri 8 January 2027** that your team accepts these items and dates, or propose others. The 1 April cut-over has a go/no-go check on **1 March 2027**, and items 03 and 04 are part of it.

## The cut-over in one paragraph
Until 31 March 2027, Flask runs everything as today. On the evening of 31 March, the Django team migrates Head Office students, courses, batches and open balances into Django. From 00:00 IST on 1 April: Head Office (institute 1) editing of students, courses and billing is locked in Flask (item 03). Django issues all new bills, receipts, refunds and credit notes. Django copies new and changed Head Office students, enrolments, courses and batches into the Flask tables, one way only (item 04), so your LMS, portal, attendance and certificates carry on unchanged. A daily report compares the two and flags any difference. Other institutes in Flask are not affected.

## Contacts
- Naveen Lakshman: product owner, approves all dates and decisions.
- Django project: questions through Naveen.
