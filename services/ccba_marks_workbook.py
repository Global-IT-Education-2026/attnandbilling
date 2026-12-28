from io import BytesIO
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from services.branch_exam_grading import BRANCH_ID, INSTITUTE_ID, mcq_mark, parse_mark


PROGRAM_ID = 26
HEADERS = ("Attempt ID", "Student code", "Student name", "MCQ / 50", "Assignments / 40", "Attendance / 10")
MAX_FILE_BYTES = 1024 * 1024
MAX_ROWS = 501


def cohort_attempts(cur):
    return cur.execute(
        """SELECT a.id, s.student_code, s.full_name, a.correct_count, a.total_questions,
                  m.assignment_marks, m.attendance_marks
           FROM lms_final_exam_attempts a
           JOIN students s ON s.id = a.student_id AND s.institute_id = a.institute_id AND s.institute_id = ? AND s.branch_id = ?
           JOIN lms_programs p ON p.id = a.course_id AND p.institute_id = s.institute_id
           JOIN lms_final_exam_applications e ON e.id = a.application_id
                AND e.student_id = s.id AND e.institute_id = s.institute_id AND e.course_id = p.id AND e.status = 'APPROVED'
           LEFT JOIN lms_final_exam_staff_marks m ON m.attempt_id = a.id AND m.institute_id = s.institute_id
           WHERE p.id = ? AND NOT EXISTS (
               SELECT 1 FROM lms_final_exam_attempts newer
               JOIN lms_final_exam_applications ne ON ne.id = newer.application_id
                    AND ne.student_id = s.id AND ne.institute_id = s.institute_id AND ne.course_id = p.id AND ne.status = 'APPROVED'
               WHERE newer.student_id = s.id AND newer.institute_id = s.institute_id AND newer.course_id = p.id
                 AND (newer.submitted_at > a.submitted_at
                      OR (newer.submitted_at = a.submitted_at AND newer.id > a.id))
           )
           ORDER BY s.student_code, s.id""",
        (INSTITUTE_ID, BRANCH_ID, PROGRAM_ID),
    ).fetchall()


def export_marks(attempts):
    book = Workbook()
    sheet = book.active
    sheet.title = "CCBA Marks"
    sheet.append(HEADERS)
    for attempt in attempts:
        sheet.append((attempt["id"], attempt["student_code"], attempt["full_name"],
                      mcq_mark(attempt), attempt["assignment_marks"], attempt["attendance_marks"]))
        for column in ("B", "C"):
            sheet[f"{column}{sheet.max_row}"].data_type = "s"
    sheet.freeze_panes = "D2"
    sheet.auto_filter.ref = sheet.dimensions
    for col, width in zip("ABCDEF", (13, 17, 32, 15, 21, 20)):
        sheet.column_dimensions[col].width = width
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="254B73" if cell.column < 5 else "176B57")
    for col, maximum in (("E", 40), ("F", 10)):
        validation = DataValidation(type="decimal", operator="between", formula1=0, formula2=maximum,
                                    allow_blank=True, showErrorMessage=True)
        validation.error = f"Enter a mark between 0 and {maximum}."
        sheet.add_data_validation(validation)
        validation.add(f"{col}2:{col}{max(sheet.max_row, 2)}")
    for row in sheet.iter_rows(min_row=2, min_col=4, max_col=6):
        for cell in row:
            cell.number_format = "0.##"
    buffer = BytesIO()
    book.save(buffer)
    buffer.seek(0)
    return buffer


def load_marks(stream, attempts):
    data = stream.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("The Excel file exceeds 1 MB.")
    try:
        with ZipFile(BytesIO(data)) as archive:
            members = archive.infolist()
            if len(members) > 100 or sum(member.file_size for member in members) > 8 * MAX_FILE_BYTES:
                raise ValueError("The Excel workbook is too large.")
        book = load_workbook(BytesIO(data), read_only=True, keep_links=False)
    except Exception as exc:
        raise ValueError("Upload a valid CCBA .xlsx download under 1 MB.") from exc
    expected = {row["id"]: row for row in attempts}
    changes = []
    seen = set()
    try:
        if "CCBA Marks" not in book.sheetnames:
            raise ValueError("The CCBA Marks sheet is missing.")
        sheet = book["CCBA Marks"]
        if sheet.max_row and sheet.max_row > MAX_ROWS:
            raise ValueError("The workbook has too many rows.")
        rows = sheet.iter_rows(max_col=6, max_row=MAX_ROWS + 1, values_only=True)
        if next(rows, None) != HEADERS:
            raise ValueError("Keep the original workbook column headers.")
        for line, (attempt_id, code, _, mcq, assignments, attendance) in enumerate(rows, start=2):
            if attempt_id is None and code is None and mcq is None and assignments is None and attendance is None:
                continue
            attempt = expected.get(attempt_id) if type(attempt_id) is int else None
            if not attempt or attempt_id in seen or code != attempt["student_code"]:
                raise ValueError(f"Row {line}: duplicate, unknown or outdated exam attempt. Download a fresh workbook.")
            seen.add(attempt_id)
            if type(mcq) not in (int, float) or abs(mcq - mcq_mark(attempt)) > 0.000001:
                raise ValueError(f"Row {line}: the MCQ mark differs from the ERP result.")
            if assignments is None and attendance is None:
                continue
            try:
                marks = (parse_mark(str(assignments), 40), parse_mark(str(attendance), 10))
            except ValueError as exc:
                raise ValueError(f"Row {line}: fill in both marks. {exc}") from exc
            saved = tuple(float(value) if value is not None else None
                          for value in (attempt["assignment_marks"], attempt["attendance_marks"]))
            if marks != saved:
                changes.append((attempt_id, *marks))
    finally:
        book.close()
    return changes
