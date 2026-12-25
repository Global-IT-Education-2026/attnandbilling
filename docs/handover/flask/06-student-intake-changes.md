# Handover 06 · New student intake: what changes in the copied student rows

**For:** the Flask team · **Sent by:** Naveen Lakshman · **Prepared:** 13 December 2026
**Adds to:** handover 04 (one-way copy) and 03 (Head Office lock). **Related security finding:** F-005 in handover 01.

From 1 April 2027, Head Office admissions happen in Django with a shorter form. The students Django copies into your `students` table will therefore have **some columns empty** that Flask fills today. Nothing changes for existing students: **their addresses, parent details and every issued document stay exactly as they are**, and the copy never clears a value already in Flask.

## 1. What a new student row will look like

| Column | From 1 April, for new Head Office students |
|---|---|
| `student_code`, `full_name`, `phone`, `email`, `date_of_birth`, `gender`, `joined_date`, `created_at`, `status`, `branch_id`, `institute_id` | Filled. `phone` is the student's WhatsApp number; `email` is always present |
| `education_level` | Filled from a single "highest completed qualification" list: None · Below 10th · 10th · 12th / PUC · Diploma · ITI · Graduate · Postgraduate · Other · Not sure. Tell us the values you expect and we'll map to them |
| `parent_name`, `parent_contact` | Filled from the student's **emergency contact** (one person: name and phone). For these new records only, the values are an emergency contact, not necessarily a parent (see 2.2) |
| `address`, `city`, `state`, `pincode` | **Empty for now.** We collect a billing address in Django, but we'll copy it into these columns only after you confirm item 2 |
| `father_name`, `mother_name`, `locality`, `landmark`, `address_type`, `alternate_phone`, `qualification`, `employment_status`, `student_location`, the 10th/PUC/degree columns | **Empty** |
| `photo_filename`, signature columns | **Empty.** Photos move to Django in Release B; signatures will be on paper |
| `portal_enabled`, `password_hash` | **Off and empty** until item 3 is done |
| `student_batches` | A row only once a batch is assigned. A student can be admitted with "batch to be assigned"; the student row is copied straight away and the batch row follows when the batch is chosen. (Flask already handles students without a batch: the portal lists courses enrolled through an invoice but not covered by a batch.) |

## 2. Questions, answers by Fri 15 Jan 2027 (with handover 04)
1. **Which templates and screens print** `address`, `city`, `state`, `pincode`, `parent_name`, `parent_contact` or `father_name`? We found them in the enrolment agreement and several billing templates; please confirm the full list, including the LMS, portal and certificates.
2. **Labels, for new records only.** The new labels apply **only to new student records that Django writes with these mappings**:
   - for those records, show `parent_name` / `parent_contact` as **"Emergency contact"**, and (once we start copying it) `address` / `city` / `state` / `pincode` as **"Billing details"**;
   - for **every existing record**, the fields keep their current meaning and labels: a parent's name and contact, and the residential address. Nothing about existing records changes.

   That means Flask has to tell the two apart. Which would you prefer: a marker Django sets on the records it writes (tell us which column or table you'd like), or a rule such as "institute 1 students created on or after 1 April 2027"? Once you confirm the labels and the marker, we'll copy the billing address into those columns for new records only.
3. **Blanks.** Please confirm every screen, PDF and export prints an empty value as blank and doesn't fail on it.
4. **Enquiries.** When a Django admission comes from an enquiry, the admission links to your `leads` row. Walk-ins are recorded directly; Django will **not** create leads. How would you like the lead marked converted: by the copy (`leads.stage`, `status`, `conversion_date` only), or by a supported job on your side?
5. **`course_admissions`.** The production schema has `course_admissions`, `admission_modules`, `invoice_item_admissions` and `training_assignments` (from `20261107_erp_data_accuracy.sql`, which isn't in `main`). Which deployed code writes them, and what does one row mean (one per student and course? per invoice?)? We need this to map existing admissions into Django on 31 March. (Also asked in handover 05.)

6. **Gender values.** Django's admission form will offer **Female, Male, Other and Prefer not to say** (staff must pick one). Flask offers only Male, Female and Other in the student form (`templates/billing/student_form.html`, where it's required), the lead form (`GENDER_OPTIONS` in `modules/leads/routes.py`) and the Excel import template's validation (`modules/reports/routes.py`). Your `students.gender` column accepts the new value, but a staff member editing such a student in Flask would have to change it, and the import would refuse it. **Please add "Prefer not to say" to those three places and confirm.** Until you do, Django keeps "Prefer not to say" switched off. (Added 14 December 2026.)

## 3. Student portal activation and reset (needed before we switch on activation)
Today, enabling the portal and resetting its password both set the password to the **student code** (F-005). Django won't copy `portal_enabled = 1` for new students until your team confirms a safe flow:
- **Activation** by a single-use link or OTP sent to the student's WhatsApp number or email, valid for a short time; the student sets their own password.
- **Reset** the same way. No password is derived from the student code, shown on screen or sent in a message.
- Each activation and reset is logged (who, when).
- The Head Office lock (handover 03) leaves **portal activation and reset open** for staff in Flask, since portal administration stays in Flask.

Until then, new Head Office students copied from Django can't use the portal; staff would activate them in Flask once the safe flow is live. **Please tell us your expected date**, so we can plan around it before 1 April.

## 4. Nothing changes for
Existing students, issued invoices and receipts, certificates already issued, and other institutes.
