"""Staff-reviewed final exam marks for Samruddi Hoskote."""

from decimal import Decimal, InvalidOperation


BRANCH_ID = 3
INSTITUTE_ID = 2


def requires_staff_grading(cur, student_id):
    return cur.execute(
        """SELECT 1 FROM students s JOIN branches b
             ON b.id = s.branch_id AND b.institute_id = s.institute_id
           WHERE s.id = ? AND b.id = ? AND b.institute_id = ?""",
        (student_id, BRANCH_ID, INSTITUTE_ID),
    ).fetchone() is not None


def parse_mark(raw, maximum):
    try:
        value = Decimal(raw)
        if value.is_finite() and 0 <= value <= maximum and value == value.quantize(Decimal("0.01")):
            return float(value)
    except (InvalidOperation, TypeError, ValueError):
        pass
    raise ValueError(f"Enter a mark from 0 to {maximum}, with at most two decimal places.")


def mcq_mark(attempt):
    count = attempt["total_questions"]
    return 50 * attempt["correct_count"] / count if count else 0


def get_marks(cur, institute_id, attempt_id):
    return cur.execute(
        """SELECT assignment_marks, attendance_marks FROM lms_final_exam_staff_marks
           WHERE institute_id = ? AND attempt_id = ?""",
        (institute_id, attempt_id),
    ).fetchone()


def save_marks(cur, institute_id, attempt_id, actor_id, assignment, attendance):
    cur.execute(
        """INSERT INTO lms_final_exam_staff_marks
               (institute_id, attempt_id, assignment_marks, attendance_marks, updated_by, updated_at)
           VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
           ON CONFLICT(institute_id, attempt_id) DO UPDATE SET
               assignment_marks = ?, attendance_marks = ?,
               updated_by = ?, updated_at = CURRENT_TIMESTAMP""",
        (institute_id, attempt_id, assignment, attendance, actor_id, assignment, attendance, actor_id),
    )


def reviewed_program_marks(cur, student_id, program_id, institute_id):
    return cur.execute(
        """SELECT a.correct_count, a.total_questions, a.submitted_at, e.id AS application_id,
                  m.assignment_marks, m.attendance_marks, m.updated_by
           FROM lms_final_exam_attempts a
           JOIN lms_final_exam_applications e
             ON e.id = a.application_id AND e.student_id = a.student_id AND e.course_id = a.course_id
           JOIN students s ON s.id = a.student_id AND s.institute_id = a.institute_id AND s.institute_id = e.institute_id
           JOIN lms_programs p ON p.id = a.course_id AND p.institute_id = s.institute_id AND p.institute_id = ?
           LEFT JOIN lms_final_exam_staff_marks m ON m.institute_id = p.institute_id AND m.attempt_id = a.id
           WHERE a.student_id = ? AND a.course_id = ? AND e.status = 'APPROVED'
           ORDER BY a.submitted_at DESC, a.id DESC LIMIT 1""",
        (institute_id, student_id, program_id),
    ).fetchone()
