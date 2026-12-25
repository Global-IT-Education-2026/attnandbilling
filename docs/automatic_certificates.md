# Automatic certificate candidates

Final exam attempts store an **LMS program ID** in `course_id`. Certificate
records and invoice items store a **billing course ID**. These IDs are not
interchangeable, even when their numbers happen to match.

The student certificate page and `scripts/auto_generate_certificates.py` share
`find_certificate_candidates` to resolve an invoiced course through:

1. Its explicit `lms_course_program_map` entries, when present.
2. `lms_programs.course_id` when the course has no explicit map.

Candidates must belong to the current institute, have a non-cancelled invoice,
have a passing exam at least 24 hours old, and have no active certificate for
that course. Selecting a candidate does not bypass
`CertificateService.issue_certificate` or its complete eligibility checklist.

## Operation after review and deployment

Opening **My Certificates** retries automatic issuance for the signed-in student
when automatic certificate generation is enabled. Existing certificates are
listed without issuing another one. Unexpected issuance failures are logged;
normal eligibility rejections do not prevent the page from loading.

Unattended generation requires a separately configured scheduled execution of
`python scripts/auto_generate_certificates.py`. The script does not create a
schedule. At investigation time, the production Cloud Run jobs and Cloud
Scheduler jobs in `asia-south1` did not include a certificate generation job.
The standalone script retains its existing institute-1 default context.

This PR does not deploy code, issue or alter production certificates, change
eligibility requirements, or create a production schedule. When releasing,
preserve production's existing exclusions for programs that require staff grading.
