"""Find certificate candidates using course-to-program relationships.

An exam attempt's course_id is an LMS program ID, not a billing course ID.
Candidate selection never issues a certificate or bypasses the eligibility service.
"""
from datetime import datetime, timedelta, timezone


def find_certificate_candidates(cur, institute_id, pass_threshold, *, student_id=None, now=None):
    if now is None:
        now = datetime.now(timezone.utc)
    cutoff = (now.astimezone(timezone.utc) - timedelta(hours=24)).strftime('%Y-%m-%d %H:%M:%S')
    student_filter = ' AND i.student_id = ?' if student_id is not None else ''
    params = [institute_id, cutoff, pass_threshold]
    if student_id is not None:
        params.append(student_id)
    return cur.execute(
        f'''SELECT DISTINCT i.student_id, ii.course_id,
                   s.full_name AS student_name, c.course_name
            FROM invoice_items ii
            JOIN invoices i ON i.id = ii.invoice_id
            JOIN students s ON s.id = i.student_id AND s.institute_id = i.institute_id
            JOIN courses c ON c.id = ii.course_id AND c.institute_id = i.institute_id
            WHERE i.institute_id = ? AND i.status != 'cancelled'
              AND NOT EXISTS (
                  SELECT 1 FROM certificates cert
                  WHERE cert.student_id = i.student_id AND cert.course_id = ii.course_id
                    AND cert.institute_id = i.institute_id AND cert.status = 'Active'
              )
              AND EXISTS (
                  SELECT 1 FROM lms_final_exam_attempts att
                  JOIN lms_programs lp ON lp.id = att.course_id AND lp.institute_id = att.institute_id
                  WHERE att.student_id = i.student_id AND att.institute_id = i.institute_id
                    AND datetime(att.submitted_at) <= ? AND att.score_percent >= ?
                    AND (
                        EXISTS (
                            SELECT 1 FROM lms_course_program_map mapping
                            WHERE mapping.course_id = ii.course_id AND mapping.program_id = lp.id
                        )
                        OR (
                            lp.course_id = ii.course_id
                            AND NOT EXISTS (
                                SELECT 1 FROM lms_course_program_map mapping
                                WHERE mapping.course_id = ii.course_id
                            )
                        )
                    )
              ) {student_filter}
            ORDER BY i.student_id, ii.course_id''',
        params,
    ).fetchall()
