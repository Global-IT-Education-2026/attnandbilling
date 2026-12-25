# Handover 03 · Head Office lock from 1 April 2027 (MIG-07)

**For:** the Flask team · **Owner of the change:** the Flask team · **Django-side ticket:** MIG-07 (spec, acceptance tests, verification only)
**Basis:** ADR-0006, condition 2, accepted by Naveen on 10 Dec 2026: *"student, course and billing editing in Flask is locked for Head Office from 1 April."*

## Flask delivery update · 25 December 2026

**Open; not implemented, scheduled or activated by PR #9.** The completed release covered export security and the gender option. It did not change Head Office write access, Cashfree posting, fee reminders or portal billing links.

The dates and acceptance tests below remain cut-over requirements. Export verification is not acceptance of the April migration lock. See [07 · Outstanding work](07-implementation-status.md).

## Dates we depend on
| Date | Milestone |
|---|---|
| **Fri 15 Jan 2027** | Spec below agreed, or changes proposed |
| **Fri 26 Feb 2027** | Lock working on **Flask staging**, switched on there for testing (part of the 1 March go/no-go) |
| **Mon 22 Mar 2027** | Lock deployed to **Flask production, switched off**, set to activate at the exact time below |
| **Thu 1 Apr 2027 00:00 IST** | Lock activates (by date/time or a flag the Flask team switches on) |
| Wed 31 Mar – Fri 2 Apr | A Flask team contact is reachable during the cut-over window |

## What must happen for institute 1 (Global IT, Head Office + Hoskote Branch) from activation
1. **Read-only:** create, edit, cancel and delete for **students** (registration, profile edits, photo/signature), **courses**, **batches and batch assignments**, **invoices, invoice items, instalments, receipts and write-offs** are refused (a clear message: "Billing and student records have moved to the new ERP"). Viewing, searching, reports and history still work.
2. **Payments:** no new Cashfree orders or payment links are created. Webhooks for **orders created before 1 April** are not posted to Flask receipts. Those payments are posted by Django against the opening balance (Django-side MIG-09). Please confirm how your webhook handler can skip posting, or point the webhook at the URL we give you by **Fri 12 Mar**.
3. **Fee reminders:** the scheduled automatic fee-reminder job (`automatic-fee-reminders` / `automatic-fee-reminders-daily`) **stops sending for institute 1**. Django sends reminders from 1 April. Otherwise students get two reminders.
4. **Student portal fee pages** (dues, pay, bill/receipt downloads) link to the Django fee page. We'll give you the URL by **Fri 12 Mar**. Bill and receipt download links already sent (`/billing/invoice/download/<token>`, `/billing/receipt/download/<token>`) **keep working** for documents issued before 1 April.
5. **Unaffected:** LMS, exams, certificates, attendance, enquiries/leads, notifications, Smart Counselling, assets, expenses and reports. Other institutes are unaffected in every module.
6. **No schema change is needed** for this lock.

## Acceptance tests (the Django team runs them with you on Flask staging by 26 Feb)
- As a Head Office admin and as staff: every create/edit/cancel route listed in 1 is refused, and views still load.
- A Cashfree order or payment link can't be created for institute 1. A webhook for a pre-lock order doesn't create a Flask receipt.
- The reminder job run for institute 1 sends nothing. For another institute it behaves as before.
- Portal fee pages point to the Django URL. An old bill download link still works.
- LMS, attendance marking and certificate issue still work for a Head Office student created **by Django's copy** (see handover 04).

## Rollback
If the cut-over is called off (go/no-go on 1 March, or the final go on 26 March), the lock stays switched off. If it must be undone after activation, the Flask team switches it off on instruction from Naveen. Django will then have issued documents that Flask doesn't know about, so this is a last resort, decided by Naveen.
