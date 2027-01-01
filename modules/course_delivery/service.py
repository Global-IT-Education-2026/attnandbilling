"""Rules of the course delivery pages: who may see which day and file, and the import."""
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from uuid import uuid4

from modules.course_delivery.package import CoursePackage, PackageError
from services.finance_ledger import IST

# Days that students keep the notes and files after their batch is marked completed.
DAYS_AFTER_BATCH_ENDS = 30

# A batch teaches a program through its course, a course-program map, or its own program access.
# This is the same rule as the Classroom Teaching page.
BATCH_TEACHES_PROGRAM = """(
    lp.course_id = b.course_id
    OR EXISTS (SELECT 1 FROM lms_batch_program_access bpa
               WHERE bpa.batch_id = b.id AND bpa.program_id = lp.id AND bpa.is_active = 1)
    OR EXISTS (SELECT 1 FROM lms_course_program_map cpm
               WHERE cpm.course_id = b.course_id AND cpm.program_id = lp.id)
)"""
LIVE_PROGRAM = "lp.is_active = 1 AND COALESCE(lp.is_deleted, 0) = 0"
# The one rule for "new course": the program has an imported package. Every other program keeps the old pages.
NEW_COURSE = "c.is_active = 1"


def now_text():
    return datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')


def today_india():
    return datetime.now(IST).date()


# ---------------------------------------------------------------- end of a batch

def record_batch_ends(conn):
    """Save the date and the students of each batch that was just marked completed.

    The ERP does not keep this date: batches.updated_at changes with every later edit.
    Only batches with openings matter, so batches from before these pages stay closed.
    Row student_id 0 is the batch itself. A batch that is no longer completed loses its
    date, and the days are counted again when it is completed again.
    """
    ended = [row['id'] for row in conn.execute("""SELECT b.id FROM batches b
        WHERE b.status = 'completed'
          AND EXISTS (SELECT 1 FROM course_delivery_openings o WHERE o.batch_id = b.id)
          AND NOT EXISTS (SELECT 1 FROM course_delivery_batch_ends e
                          WHERE e.batch_id = b.id AND e.student_id = 0 AND e.completed_on IS NOT NULL)""").fetchall()]
    resumed = [row['batch_id'] for row in conn.execute("""SELECT e.batch_id FROM course_delivery_batch_ends e
        JOIN batches b ON b.id = e.batch_id
        WHERE e.student_id = 0 AND e.completed_on IS NOT NULL AND b.status != 'completed'""").fetchall()]
    today = today_india().isoformat()
    for batch_id in ended:
        # The automatic completion marks the batch and its active students with the same time.
        # A student with another time was completed or moved earlier and had already left.
        conn.execute("""INSERT OR IGNORE INTO course_delivery_batch_ends (batch_id, student_id, completed_on)
            SELECT sb.batch_id, sb.student_id, ? FROM student_batches sb JOIN batches b ON b.id = sb.batch_id
            WHERE sb.batch_id = ? AND (sb.status = 'active'
                OR (sb.status = 'completed' AND sb.updated_at = b.updated_at))""", (today, batch_id))
        conn.execute("""INSERT OR IGNORE INTO course_delivery_batch_ends (batch_id, student_id, completed_on)
            VALUES (?, 0, ?)""", (batch_id, today))
        conn.execute("""UPDATE course_delivery_batch_ends SET completed_on = ?
            WHERE batch_id = ? AND completed_on IS NULL""", (today, batch_id))
    for batch_id in resumed:
        conn.execute("UPDATE course_delivery_batch_ends SET completed_on = NULL WHERE batch_id = ?", (batch_id,))
    if ended or resumed:
        conn.commit()


# ---------------------------------------------------------------- student side

def student_openings(conn, institute_id, student_id, course_id):
    """Return the student's open days, and the last date of access if a batch has ended.

    The days are {day_id: {batch_id: {file ids opened one by one}}}.
    """
    first_end = (today_india() - timedelta(days=DAYS_AFTER_BATCH_ENDS)).isoformat()
    rows = conn.execute(f"""
        SELECT o.day_id, o.batch_id, o.file_id,
               CASE WHEN b.status = 'completed' THEN e.completed_on END AS completed_on
        FROM course_delivery_openings o
        JOIN course_delivery_days d ON d.id = o.day_id AND d.is_active = 1
        JOIN course_delivery_courses c ON c.id = d.course_id AND c.institute_id = o.institute_id
        JOIN lms_programs lp ON lp.id = c.program_id AND lp.institute_id = c.institute_id
        JOIN student_batches sb ON sb.batch_id = o.batch_id
        JOIN batches b ON b.id = o.batch_id
        JOIN branches br ON br.id = b.branch_id AND br.institute_id = o.institute_id
        LEFT JOIN course_delivery_batch_ends e ON e.batch_id = b.id AND e.student_id = sb.student_id
        WHERE o.institute_id = ? AND sb.student_id = ? AND c.id = ? AND o.is_live = 1 AND {NEW_COURSE}
          AND ((b.status = 'active' AND sb.status = 'active')
               OR (b.status = 'completed' AND sb.status IN ('active', 'completed') AND e.completed_on >= ?))
          AND {LIVE_PROGRAM} AND {BATCH_TEACHES_PROGRAM}
    """, (institute_id, student_id, course_id, first_end)).fetchall()
    opened = {row['day_id']: {} for row in rows if row['file_id'] == 0}
    for row in rows:
        if row['file_id'] == 0:
            opened[row['day_id']].setdefault(row['batch_id'], set())
    for row in rows:
        batch_files = opened.get(row['day_id'], {}).get(row['batch_id'])
        if row['file_id'] and batch_files is not None:
            batch_files.add(row['file_id'])
    ends = [row['completed_on'] for row in rows if row['completed_on']]
    last_date = date.fromisoformat(max(ends)) + timedelta(days=DAYS_AFTER_BATCH_ENDS) if ends else None
    return opened, last_date


def batch_that_opened(file, day_openings):
    """Return the id of one batch of the student for which this file is open, or None."""
    for batch_id in sorted(day_openings):
        if file['opens'] == 'with_day' or file['id'] in day_openings[batch_id]:
            return batch_id
    return None


def get_course(conn, institute_id, course_id):
    return conn.execute(f"""
        SELECT c.* FROM course_delivery_courses c
        JOIN lms_programs lp ON lp.id = c.program_id AND lp.institute_id = c.institute_id
        WHERE c.id = ? AND c.institute_id = ? AND {NEW_COURSE} AND {LIVE_PROGRAM}
    """, (course_id, institute_id)).fetchone()


def student_new_courses(conn, institute_id, student_id):
    """Return {program_id: {course_id, days}} for the new courses this student has access to.

    The access rule is the one of _has_program_access in modules/students/routes.py.
    """
    rows = conn.execute(f"""
        SELECT c.program_id, c.id AS course_id,
               (SELECT COUNT(*) FROM course_delivery_days d WHERE d.course_id = c.id AND d.is_active = 1) AS day_count
        FROM course_delivery_courses c
        JOIN lms_programs lp ON lp.id = c.program_id AND lp.institute_id = c.institute_id
        WHERE c.institute_id = ? AND {NEW_COURSE} AND {LIVE_PROGRAM}
          AND EXISTS (SELECT 1 FROM lms_student_program_access spa
                      WHERE spa.student_id = ? AND spa.program_id = lp.id AND spa.is_active = 1
                        AND COALESCE(spa.access_status, 'active') = 'active'
                        AND (spa.access_end_date IS NULL OR spa.access_end_date >= date('now')))
    """, (institute_id, student_id)).fetchall()
    return {row['program_id']: {'course_id': row['course_id'], 'days': row['day_count']} for row in rows}


def old_content(conn, program_id):
    """Count the old chapters of a program, from the master library and from before it."""
    return sum(conn.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE program_id = ?", (program_id,)).fetchone()['n']
               for table in ('lms_program_chapters', 'lms_chapters'))


def list_courses(conn, institute_id):
    return conn.execute(f"""
        SELECT c.id, c.program_id, c.title, c.imported_at FROM course_delivery_courses c
        JOIN lms_programs lp ON lp.id = c.program_id AND lp.institute_id = c.institute_id
        WHERE c.institute_id = ? AND {NEW_COURSE} AND {LIVE_PROGRAM} ORDER BY c.title, c.id
    """, (institute_id,)).fetchall()


def list_days(conn, course_id):
    return conn.execute("""SELECT id, day_number, title FROM course_delivery_days
        WHERE course_id = ? AND is_active = 1 ORDER BY day_number""", (course_id,)).fetchall()


def get_day(conn, course_id, number, columns):
    return conn.execute(f"""SELECT id, day_number, title, book_page, {columns} FROM course_delivery_days
        WHERE course_id = ? AND day_number = ? AND is_active = 1""", (course_id, number)).fetchone()


def day_files(conn, day_id):
    return conn.execute("""SELECT id, file_name, size_bytes, storage_path, opens, opens_when
        FROM course_delivery_files WHERE day_id = ? AND is_active = 1 ORDER BY sort_order, id""", (day_id,)).fetchall()


def get_file(conn, course_id, file_id):
    return conn.execute("""SELECT f.id, f.day_id, f.file_name, f.storage_path, f.opens
        FROM course_delivery_files f JOIN course_delivery_days d ON d.id = f.day_id
        WHERE f.id = ? AND d.course_id = ? AND f.is_active = 1 AND d.is_active = 1""", (file_id, course_id)).fetchone()


# ---------------------------------------------------------------- trainer side

def _batch_scope(user):
    """Admins use every batch. Staff use their own, and those without a trainer in their branches."""
    if user['role'] == 'admin':
        return '1 = 1', ()
    return ("(b.trainer_id = ? OR (b.trainer_id IS NULL AND (? = 1 OR b.branch_id = ?)))",
            (user['id'], 1 if user['can_view_all_branches'] else 0, user['branch_id']))


def trainer_batches(conn, institute_id, user, batch_id=None, course_id=None):
    """Active batches this person may teach, one row for each imported course."""
    scope, params = _batch_scope(user)
    sql = f"""
        SELECT b.id AS batch_id, b.batch_name, b.start_time, b.end_time, b.branch_id, br.branch_name,
               c.id AS course_id, c.title AS course_title, c.program_id
        FROM batches b
        JOIN branches br ON br.id = b.branch_id
        JOIN course_delivery_courses c ON c.institute_id = br.institute_id
        JOIN lms_programs lp ON lp.id = c.program_id AND lp.institute_id = c.institute_id
        WHERE br.institute_id = ? AND b.status = 'active' AND {NEW_COURSE} AND {LIVE_PROGRAM}
          AND {BATCH_TEACHES_PROGRAM} AND {scope}"""
    params = (institute_id, *params)
    if batch_id is not None:
        sql, params = sql + ' AND b.id = ?', (*params, batch_id)
    if course_id is not None:
        sql, params = sql + ' AND c.id = ?', (*params, course_id)
    return conn.execute(sql + ' ORDER BY b.batch_name, b.id, c.title', params).fetchall()


def get_batch(conn, institute_id, user, batch_id):
    """An active batch this person may teach, with a new or an old course."""
    scope, params = _batch_scope(user)
    return conn.execute(f"""SELECT b.id, b.batch_name FROM batches b JOIN branches br ON br.id = b.branch_id
        WHERE br.institute_id = ? AND b.status = 'active' AND {scope} AND b.id = ?""",
                        (institute_id, *params, batch_id)).fetchone()


def batch_programs(conn, institute_id, batch_id):
    rows = conn.execute(f"""SELECT DISTINCT lp.id FROM lms_programs lp
        JOIN branches br ON br.institute_id = lp.institute_id JOIN batches b ON b.branch_id = br.id
        WHERE lp.institute_id = ? AND b.id = ? AND {LIVE_PROGRAM} AND {BATCH_TEACHES_PROGRAM}""", (institute_id, batch_id))
    return {row['id'] for row in rows.fetchall()}


def live_openings(conn, batch_id, day_id):
    """Return {file_id: opening} with 0 for the day itself."""
    rows = conn.execute("""
        SELECT o.file_id, o.opened_at, u.full_name AS opened_by_name
        FROM course_delivery_openings o LEFT JOIN users u ON u.id = o.opened_by
        WHERE o.batch_id = ? AND o.day_id = ? AND o.is_live = 1""", (batch_id, day_id)).fetchall()
    return {row['file_id']: row for row in rows}


def open_days(conn, batch_id, course_id):
    rows = conn.execute("""SELECT o.day_id FROM course_delivery_openings o
        JOIN course_delivery_days d ON d.id = o.day_id
        WHERE o.batch_id = ? AND d.course_id = ? AND o.file_id = 0 AND o.is_live = 1""", (batch_id, course_id))
    return {row['day_id'] for row in rows.fetchall()}


def open_part(conn, institute_id, batch_id, day_id, file_id, user_id):
    # The unique key makes a second click, or two trainers at once, one opening.
    conn.execute("""INSERT OR IGNORE INTO course_delivery_openings
        (institute_id, batch_id, day_id, file_id, is_live, opened_by, opened_at) VALUES (?, ?, ?, ?, 1, ?, ?)""",
                 (institute_id, batch_id, day_id, file_id, user_id, now_text()))


def close_part(conn, batch_id, day_id, file_id, user_id):
    """Close one file, or the day together with every file that was opened for it."""
    sql = """UPDATE course_delivery_openings SET is_live = NULL, closed_by = ?, closed_at = ?
             WHERE batch_id = ? AND day_id = ? AND is_live = 1"""
    params = (user_id, now_text(), batch_id, day_id)
    if file_id:
        sql, params = sql + ' AND file_id = ?', (*params, file_id)
    conn.execute(sql, params)


def log_trainer_view(conn, institute_id, user_id, batch_id, course_id, day_id, section):
    conn.execute("""INSERT INTO course_delivery_trainer_views
        (institute_id, user_id, batch_id, course_id, day_id, section, viewed_at) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                 (institute_id, user_id, batch_id, course_id, day_id, section, now_text()))


def log_download(conn, institute_id, file, batch_id, student_id=None, user_id=None):
    conn.execute("""INSERT INTO course_delivery_downloads
        (institute_id, file_id, file_name, student_id, user_id, batch_id, downloaded_at) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                 (institute_id, file['id'], file['file_name'], student_id, user_id, batch_id, now_text()))


# ---------------------------------------------------------------- import

def list_programs(conn, institute_id):
    return conn.execute(f"""SELECT lp.id, lp.program_name FROM lms_programs lp
        WHERE lp.institute_id = ? AND {LIVE_PROGRAM} ORDER BY lp.program_name, lp.id""", (institute_id,)).fetchall()


def get_program(conn, institute_id, program_id):
    return conn.execute(f"""SELECT lp.id, lp.program_name FROM lms_programs lp
        WHERE lp.id = ? AND lp.institute_id = ? AND {LIVE_PROGRAM}""", (program_id, institute_id)).fetchone()


def _new_path(kind):
    # Random name without the real file name: the path is never shown and cannot be guessed.
    return f'course_delivery/{kind}/{uuid4().hex}.bin'


def stage_import(conn, storage, institute_id, program_id, user_id, data):
    """Check a package and keep it in private storage until the admin confirms it."""
    CoursePackage(data)
    path = storage.upload_file(data, _new_path('packages'), content_type='application/octet-stream')
    older = conn.execute("""SELECT id, storage_path FROM course_delivery_imports
        WHERE institute_id = ? AND program_id = ? AND status = 'pending'""", (institute_id, program_id)).fetchall()
    try:
        for row in older:
            _claim(conn, row['id'], 'replaced')
        conn.execute("""INSERT INTO course_delivery_imports
            (institute_id, program_id, status, package_sha256, storage_path, created_by, created_at)
            VALUES (?, ?, 'pending', ?, ?, ?, ?)""",
                     (institute_id, program_id, sha256(data).hexdigest(), path, user_id, now_text()))
        import_id = conn.execute("SELECT id FROM course_delivery_imports WHERE storage_path = ?", (path,)).fetchone()['id']
        conn.commit()
    except Exception:
        conn.rollback()
        storage.delete_file(path)
        raise
    for row in older:
        storage.delete_file(row['storage_path'])
    return import_id


def get_pending_import(conn, institute_id, import_id):
    return conn.execute(f"""SELECT i.*, lp.program_name FROM course_delivery_imports i
        JOIN lms_programs lp ON lp.id = i.program_id AND lp.institute_id = i.institute_id
        WHERE i.id = ? AND i.institute_id = ? AND i.status = 'pending' AND {LIVE_PROGRAM}""",
                        (import_id, institute_id)).fetchone()


def load_staged_package(storage, pending):
    data = storage.download_file(pending['storage_path'])
    if sha256(data).hexdigest() != pending['package_sha256']:
        raise PackageError('The saved package has changed. Upload it again.')
    return CoursePackage(data)


def _claim(conn, import_id, status):
    claimed = conn.execute("""UPDATE course_delivery_imports SET status = ?, finished_at = ?
        WHERE id = ? AND status = 'pending'""", (status, now_text(), import_id))
    if claimed.rowcount != 1:
        raise PackageError('This import was already finished.')


def cancel_import(conn, storage, pending):
    _claim(conn, pending['id'], 'cancelled')
    conn.commit()
    storage.delete_file(pending['storage_path'])


def switches_old_course(conn, pending):
    """Return the number of old chapters when this import moves an old course to the new pages, or 0."""
    if conn.execute(f"SELECT 1 FROM course_delivery_courses c WHERE c.program_id = ? AND {NEW_COURSE}",
                    (pending['program_id'],)).fetchone():
        return 0
    return old_content(conn, pending['program_id'])


def confirm_import(conn, storage, pending, user_id, switch_old=False):
    """Replace the content of the course in one transaction. Openings and logs stay."""
    if not switch_old and switches_old_course(conn, pending):
        raise PackageError('This program is an old course with its own chapters. Tick the box to move it to the new pages.')
    package = load_staged_package(storage, pending)
    uploaded = []
    try:
        for day in package.days:
            for file in day['files']:
                file['storage_path'] = storage.upload_file(
                    package.read_file(file['path']), _new_path('files'), content_type='application/octet-stream')
                uploaded.append(file['storage_path'])
        _claim(conn, pending['id'], 'imported')
        course_id, replaced = _save(conn, package, pending, user_id)
        conn.commit()
    except Exception:
        conn.rollback()
        for path in uploaded:
            storage.delete_file(path)
        raise
    for path in [*replaced, pending['storage_path']]:
        storage.delete_file(path)
    return course_id


def remove_course(conn, storage, course, user_id):
    """Take the package away, so that the program uses the old pages again. The records stay."""
    now = now_text()
    days = 'SELECT id FROM course_delivery_days WHERE course_id = ?'
    paths = [row['storage_path'] for row in conn.execute(
        f"SELECT storage_path FROM course_delivery_files WHERE is_active = 1 AND day_id IN ({days})",
        (course['id'],)).fetchall()]
    conn.execute(f"""UPDATE course_delivery_openings SET is_live = NULL, closed_by = ?, closed_at = ?
        WHERE is_live = 1 AND day_id IN ({days})""", (user_id, now, course['id']))
    conn.execute(f"UPDATE course_delivery_files SET is_active = 0, updated_at = ? WHERE day_id IN ({days})", (now, course['id']))
    conn.execute("UPDATE course_delivery_days SET is_active = 0, updated_at = ? WHERE course_id = ?", (now, course['id']))
    conn.execute("UPDATE course_delivery_courses SET is_active = 0 WHERE id = ?", (course['id'],))
    conn.commit()
    for path in paths:
        storage.delete_file(path)


def _save(conn, package, pending, user_id):
    now = now_text()
    conn.execute("""INSERT INTO course_delivery_courses
        (institute_id, program_id, title, student_reference, trainer_reference, is_active, imported_by, imported_at)
        VALUES (?, ?, ?, ?, ?, 1, ?, ?)
        ON CONFLICT(institute_id, program_id) DO UPDATE SET title = excluded.title,
            student_reference = excluded.student_reference, trainer_reference = excluded.trainer_reference,
            is_active = excluded.is_active,
            imported_by = excluded.imported_by, imported_at = excluded.imported_at""",
                 (pending['institute_id'], pending['program_id'], package.title, package.student_reference,
                  json.dumps(package.trainer_reference, ensure_ascii=False), user_id, now))
    course_id = conn.execute("""SELECT id FROM course_delivery_courses
        WHERE institute_id = ? AND program_id = ?""", (pending['institute_id'], pending['program_id'])).fetchone()['id']
    replaced = [row['storage_path'] for row in conn.execute("""SELECT f.storage_path FROM course_delivery_files f
        JOIN course_delivery_days d ON d.id = f.day_id
        WHERE d.course_id = ? AND f.is_active = 1""", (course_id,)).fetchall()]
    conn.execute("""UPDATE course_delivery_files SET is_active = 0
        WHERE day_id IN (SELECT id FROM course_delivery_days WHERE course_id = ?)""", (course_id,))
    conn.execute("UPDATE course_delivery_days SET is_active = 0 WHERE course_id = ?", (course_id,))
    for day in package.days:
        conn.execute("""INSERT INTO course_delivery_days
            (course_id, day_number, title, book_page, notes_html, trainer_json, is_active, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, 1, ?)
            ON CONFLICT(course_id, day_number) DO UPDATE SET title = excluded.title, book_page = excluded.book_page,
                notes_html = excluded.notes_html, trainer_json = excluded.trainer_json,
                is_active = excluded.is_active, updated_at = excluded.updated_at""",
                     (course_id, day['number'], day['title'], day['book_page'], day['notes'],
                      json.dumps(day['trainer'], ensure_ascii=False), now))
        day_id = conn.execute("""SELECT id FROM course_delivery_days
            WHERE course_id = ? AND day_number = ?""", (course_id, day['number'])).fetchone()['id']
        for order, file in enumerate(day['files']):
            conn.execute("""INSERT INTO course_delivery_files
                (day_id, file_name, size_bytes, storage_path, opens, opens_when, sort_order, is_active, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(day_id, file_name) DO UPDATE SET file_name = excluded.file_name,
                    size_bytes = excluded.size_bytes, storage_path = excluded.storage_path, opens = excluded.opens,
                    opens_when = excluded.opens_when, sort_order = excluded.sort_order,
                    is_active = excluded.is_active, updated_at = excluded.updated_at""",
                         (day_id, file['name'], file['size'], file['storage_path'], file['opens'], file['when'], order, now))
    # Content that left the course must not come back already open in a later import.
    conn.execute("""UPDATE course_delivery_openings SET is_live = NULL, closed_by = ?, closed_at = ?
        WHERE is_live = 1 AND (
            day_id IN (SELECT id FROM course_delivery_days WHERE course_id = ? AND is_active = 0)
            OR file_id IN (SELECT f.id FROM course_delivery_files f JOIN course_delivery_days d ON d.id = f.day_id
                           WHERE d.course_id = ? AND f.is_active = 0))""", (user_id, now, course_id, course_id))
    return course_id, replaced
