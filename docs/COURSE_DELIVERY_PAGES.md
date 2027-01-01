# Course delivery pages

Two pages for new courses: **My Course Days** for students and **Course Days** for trainers.
Admins fill them by importing one course package zip for an LMS program.
Exam, billing and attendance code is not changed, and the old lesson pages stay as they are.

## Design, checked against the code

| Need | How it is done |
| --- | --- |
| Works for all courses | Content belongs to an LMS program. Nothing is written for one course |
| Student rules | `student_login_required` (login, timeout, password change, fee lock) and `_has_program_access` are reused |
| Open for a batch | The student needs an active place in an active batch that teaches the program, and a live opening for that batch. For a completed batch see the next section |
| Trainer rules | Admin: every active batch of the institute. Staff: batches where they are the trainer, and batches with no trainer in their own branch (all branches if their account allows it) |
| Batch to program | Same as Classroom Teaching: course, course-program map, or batch program access. Its "similar name" and "show all programs" guesses are not used |
| Files | Stored and read with `services/storage.py`, so cloud storage works. Names in storage are random. The app sends the file; there is no public link |
| Secondary institutes | `course_delivery.` is in the same allow list and `lms` plan feature as the other LMS pages in `app.py` |
| Demo mode | Demo students have no batch, so these pages answer 404 and the menu link is hidden |

No access is answered with 404. A visitor who is not logged in goes to the login page, like on the other pages.

## New and old courses

A program is a **new course** when it has an imported package (an active row in `course_delivery_courses`; `NEW_COURSE` in `service.py`). Every other program is an old course and keeps its pages.

| | New course | Old course |
| --- | --- | --- |
| Student dashboard card | Number of days, opens My Course Days | Chapters and topics, as before |
| Student menu | Shows My Course Days | No new link |
| Course Days for trainers | Lists its active batches | `/course-delivery/batch/<id>` explains it and links to Classroom Teaching |
| Classroom Teaching, `/lms_admin/batch/<id>/teach` | Leads to Course Days. `show_students=1` still shows the student list | As before |

A batch that teaches both kinds keeps Classroom Teaching for its old course.
Importing into a program that has old chapters needs an extra tick from the admin. The old content is not deleted.
Removing the package (Import a course > Remove) closes its days, deletes its stored files and brings the old pages back. Openings and downloads stay on record.

## Opening

- A day opens with its notes and its `with_day` files.
- Each `by_trainer` file has its own button and state for each batch. The trainer sees its `when` text. Students never see `when`, and they do not see the file before it opens.
- Closing a day also closes its files. Opening the day again does not open them.
- Every opening and closing stays in `course_delivery_openings` with person and time.
- Opening My notes, Answers or the trainer reference is logged, and so is each download.

## After a batch is completed

Students keep the days and files that were open for their batch for 30 more days (`DAYS_AFTER_BATCH_ENDS` in `service.py`).
Completed on 1 January means access until the end of 31 January, by the date in India. The student page shows the last date.

- The ERP has no reliable completion date (`batches.updated_at` changes with every edit). So after a batch page marks a batch completed, `record_batch_ends` saves the date and the students in `course_delivery_batch_ends`. The batch code is not changed.
- A batch whose planned end date has passed is marked completed when staff next open the attendance dashboard or the batch list. The 30 days count from that day, not from the planned end date.
- A new page or script that changes the batch status must be added to `BATCH_STATUS_PAGES`, or call `record_batch_ends`. Otherwise the date is saved at the next visit to a batch page.
- A batch set back to active loses its date. The 30 days start again when it is completed again.
- No saved date means no access: batches completed before these pages, cancelled batches, and students who left or moved before the end.

## Package, format 1

`package.json`: `format` 1, `course`, `days[]`, optional `student_reference` (HTML) and `trainer_reference` (JSON list of `{title, html}`).
Each day: `day`, `title`, optional `book_page`, `notes` (HTML), `trainer` (JSON with `show_to_class`, `my_notes`, `answers`, and optional `day` and `title`; `day` must match), `files[]` (can be empty).
Each file: `path`, `name`, `opens` (`with_day` or `by_trainer`) and, for `by_trainer`, `when`. The earlier `after_hour_1` is read as `by_trainer`.

The whole package is checked before anything is saved: paths, links, sizes, types, missing files, and the words Trainer, Exam or Key in student file names, also inside zips. HTML is cleaned with an allow list.
Limits: package 30 MB (the live server accepts requests up to 32 MB), 80 MB unpacked, 25 MB for one student file.

Importing again replaces the content. Openings and logs stay. Days and files that are not in the new package are closed.

Never commit a course package. The repository is public.

## Going live (needs separate approval)

1. Back up the database.
2. Apply `migrations/20270101_course_delivery.sql`. It adds eight tables and changes none.
3. Release the application.
4. Import one course as admin and check it with one batch.

Rollback: release the previous application version. The new tables can stay.

## Try it on a computer

`python scripts/course_delivery_demo.py` starts a temporary copy with invented people and invoices, and prints the addresses, the logins and a new password at each start.
It loads up to two `*_Course-Package.zip` files from the folder in `COURSE_PACKAGES` (or a `course-packages` folder in OneDrive), else an invented sample. Course packages have answers: keep them out of the repository.
A few old admin pages use MySQL-only SQL or tables (for example Review Queue) and do not work in this SQLite demo.
Tests: `python -m pytest tests/test_course_delivery.py`.
