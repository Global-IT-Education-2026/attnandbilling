# Handover 04 · One-way copy from Django into Flask tables (ADR-0006)

**For:** the Flask team · **Basis:** ADR-0006, accepted by Naveen on 10 Dec 2026 with these conditions: the copy is **one-way (Django → Flask)**; Head Office editing is locked in Flask from 1 April (handover 03); **a daily comparison report flags any difference**.

## Flask delivery update · 25 December 2026

**Open; not implemented or production-verified by PR #9.** No copy job, dedicated database account, grants, reconciliation schedule or Django-to-Flask writes were created by that release.

The gender option is ready on the Flask side. Required-field mappings, side effects, caching, IDs, grants and staging acceptance remain to be agreed. The export/gender release made no schema changes. See [07 · Outstanding work](07-implementation-status.md).

## 1. What Django will do (from 1 April 2027)
- Django becomes the system of record for **institute 1** students, enrolments, courses and batches.
- For institute 1 only, Django **writes new and changed rows** into these Flask tables within minutes: `students`, `student_batches`, `courses`, `batches`. It **never deletes** rows, never writes other institutes' data, and never changes table structure.
- Nothing is ever copied from Flask back to Django.
- A daily report compares Django records with their Flask copies and sends any difference to Naveen (and to you if you'd like).
- Before 1 April, the copy runs only on **Flask staging**, for testing.

## 2. What we need from the Flask team

### Answers by Fri 15 Jan 2027
1. **Required values and rules** when a student is created or changed in these tables: how `student_code` is generated, required fields, allowed `status` values, date/time text formats you rely on, and portal fields (`password_hash`, portal on/off, `password_changed_at`). We plan to copy `student_code` from Django, which reads your existing series. Confirm that's safe.
2. **Side effects** Flask performs when it creates or changes a student, course, batch or batch assignment that the LMS, portal, attendance or certificates depend on. For example: rows in `lms_student_program_access` / `lms_batch_program_access`, course→program mapping, activity logs, caches, notifications. Should the copy create these rows too, or do you prefer to give us a supported way (a stored procedure, an internal endpoint or a job) to trigger them?
3. **Caching:** does Flask cache any of these records (tenant, course or company caches) so that a row written directly would be stale? How long, and how can it be cleared?
4. **IDs:** may Django insert with MySQL auto-increment ids in these tables, keeping a mapping on the Django side? Any id you need us to reserve?
5. Anything in these tables that **must not** be written by anyone other than Flask.

### Database access
- **Staging by Fri 12 Feb 2027**, **production by Mon 22 Mar 2027:** a dedicated database user for the copy job (Cloud SQL IAM user, name to be agreed, e.g. `erp-django-sync`) with **SELECT, INSERT, UPDATE on `students`, `student_batches`, `courses`, `batches` only**, plus SELECT on any table needed to check the side effects in 2. No DELETE, no DDL. (Naveen may grant this himself as the database owner, with your agreement.)

### Testing by Fri 5 Mar 2027
- On Flask staging, students and batches created by Django's copy work in your **LMS, student portal, attendance marking and certificate issue**. We provide the masked staging data and the test students. You confirm the results.

## 3. Daily difference report
Django compares, per Head Office record: existence, `student_code`, name, phone, status, course, batch and enrolment fields. Any difference is reported the next morning. If the report shows a difference caused by a Flask-side write after 1 April (which the lock should prevent), we'll tell you which route wrote it.

## 4. When it ends
The copy runs until the last Flask module that reads these tables (LMS, attendance, certificates) is retired for Head Office, expected during FY 2027-28. Each retirement gets its own handover note.

## 5. Ongoing: notice of schema changes
Until then, please give **two weeks' notice** of any structural change (new NOT NULL columns, renamed or dropped columns, new constraints or triggers) on the tables Django reads or writes: `students`, `student_batches`, `courses`, `batches`, `invoices`, `invoice_items`, `installment_plans`, `receipts`, `bad_debt_writeoffs`, `cashfree_orders`, `cashfree_payment_link_orders`, `attendance_records`, `institutes`, `branches`, `users`.
