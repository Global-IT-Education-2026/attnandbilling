"""Course days: a student page, a trainer page and the package import for every course."""
from contextlib import closing
from functools import wraps
from io import BytesIO
import json
import logging

from flask import abort, flash, g, redirect, render_template, request, send_file, session, url_for

from db import get_conn, log_activity
from modules.course_delivery import course_delivery_bp, service
from modules.course_delivery.package import MAX_PACKAGE_BYTES, MB, PackageError
from modules.students.routes import _has_program_access, student_login_required
from services.storage import get_storage_service
from services.subscriptions import SubscriptionError
from services.tenant_context import get_current_institute_id

logger = logging.getLogger('app.course_delivery')
# Every page that can change the status of a batch.
BATCH_STATUS_PAGES = {'attendance.dashboard', 'attendance.list_batches', 'attendance.edit_batch', 'attendance.delete_batch'}
TABS = {'show': 'Show to class', 'notes': 'My notes', 'answers': 'Answers', 'after': 'After class'}


def _database(view):
    """Open one connection for the request and always close it."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        conn = get_conn()
        try:
            return view(conn, get_current_institute_id(default=1), *args, **kwargs)
        finally:
            conn.close()
    return wrapper


def _student_page(view):
    """Existing student login, timeout, password and fee rules, then a live check of the student."""
    @student_login_required
    @_database
    @wraps(view)
    def wrapper(conn, institute_id, *args, **kwargs):
        student = conn.execute("""SELECT id, full_name, student_code FROM students
            WHERE id = ? AND institute_id = ? AND status != 'dropped' AND portal_enabled = 1""",
                               (session['student_id'], institute_id)).fetchone()
        if session.get('demo_mode') or not student:
            abort(404)
        return view(conn, institute_id, student, *args, **kwargs)
    return wrapper


def _staff_user(conn, institute_id):
    # The role is read again, so a changed or disabled account loses access at once.
    return conn.execute("""SELECT id, full_name, role, branch_id, can_view_all_branches FROM users
        WHERE id = ? AND institute_id = ? AND is_active = 1 AND role IN ('admin', 'staff')""",
                        (session['user_id'], institute_id)).fetchone()


def _staff_page(admin_only=False):
    def decorate(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            if 'user_id' not in session:
                if 'student_id' in session:
                    abort(404)
                flash('Please login first.', 'warning')
                return redirect(url_for('core.login'))
            return checked(*args, **kwargs)

        @_database
        def checked(conn, institute_id, *args, **kwargs):
            user = _staff_user(conn, institute_id)
            if not user or (admin_only and user['role'] != 'admin'):
                abort(404)
            return view(conn, institute_id, user, *args, **kwargs)
        return wrapper
    return decorate


@course_delivery_bp.after_request
def _keep_private(response):
    response.headers['Cache-Control'] = 'private, no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@course_delivery_bp.after_app_request
def _record_batch_ends(response):
    """Note the date when a batch page marks a batch completed, without changing that page."""
    if request.endpoint in BATCH_STATUS_PAGES:
        try:
            with closing(get_conn()) as conn:
                service.record_batch_ends(conn)
        except Exception:
            # The batch page must still work. The next batch page tries again.
            logger.exception('The end of a batch could not be recorded')
    return response


@course_delivery_bp.app_context_processor
def _new_courses_for_templates():
    """Give the student menu and dashboard {program_id: {course_id, days}} of the new courses."""
    def course_delivery_programs():
        if 'student_id' not in session or session.get('demo_mode'):
            return {}
        if 'course_delivery_programs' not in g:
            try:
                with closing(get_conn()) as conn:
                    g.course_delivery_programs = service.student_new_courses(
                        conn, get_current_institute_id(default=1), session['student_id'])
            except Exception:
                # The old student pages must never stop because of the new ones.
                logger.exception('The new courses of a student could not be read')
                g.course_delivery_programs = {}
        return g.course_delivery_programs
    return {'course_delivery_programs': course_delivery_programs}


@course_delivery_bp.before_app_request
def _teach_new_courses_on_course_days():
    """Classroom Teaching has no topics for a new course, so lead its trainer to Course Days.

    Old courses, and the student list of a batch (show_students), stay on the old page.
    """
    if (request.endpoint != 'lms_admin.classroom_teach_mode' or 'user_id' not in session
            or 'show_students' in request.args):
        return None
    batch_id, program_id = request.view_args['batch_id'], request.args.get('program_id', type=int)
    try:
        with closing(get_conn()) as conn:
            institute_id = get_current_institute_id(default=1)
            user = _staff_user(conn, institute_id)
            new = {row['program_id']: row['course_id'] for row in
                   service.trainer_batches(conn, institute_id, user, batch_id)} if user else {}
            if program_id in new:
                return redirect(url_for('course_delivery.trainer_course', batch_id=batch_id, course_id=new[program_id]))
            if new and not program_id and service.batch_programs(conn, institute_id, batch_id) <= set(new):
                return redirect(url_for('course_delivery.batch_courses', batch_id=batch_id))
    except Exception:
        logger.exception('The course of batch %s could not be checked', batch_id)
    return None


def _long_date(value):
    return f'{value.day} {value:%B %Y}' if value else None


def _send(file):
    try:
        data = get_storage_service().download_file(file['storage_path'])
    except Exception:
        logger.exception('Course file %s could not be read from storage', file['id'])
        abort(404)
    return send_file(BytesIO(data), mimetype='application/octet-stream', as_attachment=True,
                     download_name=file['file_name'], max_age=0)


# ---------------------------------------------------------------- student pages

def _student_course(conn, institute_id, student, course_id):
    course = service.get_course(conn, institute_id, course_id)
    if not course or not _has_program_access(conn, course['program_id'], student['id']):
        abort(404)
    opened, last_date = service.student_openings(conn, institute_id, student['id'], course_id)
    return course, opened, _long_date(last_date)


@course_delivery_bp.get('/student/course-days')
@_student_page
def student_courses(conn, institute_id, student):
    courses = [course for course in service.list_courses(conn, institute_id)
               if _has_program_access(conn, course['program_id'], student['id'])]
    if len(courses) == 1:
        return redirect(url_for('course_delivery.student_course', course_id=courses[0]['id']))
    last_dates = {course['id']: _long_date(service.student_openings(conn, institute_id, student['id'], course['id'])[1])
                  for course in courses}
    return render_template('course_delivery/student_courses.html', courses=courses, last_dates=last_dates)


@course_delivery_bp.get('/student/course-days/<int:course_id>')
@_student_page
def student_course(conn, institute_id, student, course_id):
    course, opened, last_date = _student_course(conn, institute_id, student, course_id)
    return render_template('course_delivery/student_course.html', course=course, opened=opened, last_date=last_date,
                           days=service.list_days(conn, course_id))


@course_delivery_bp.get('/student/course-days/<int:course_id>/day/<int:number>')
@_student_page
def student_day(conn, institute_id, student, course_id, number):
    course, opened, _ = _student_course(conn, institute_id, student, course_id)
    day = service.get_day(conn, course_id, number, 'notes_html')
    if not day or day['id'] not in opened:
        abort(404)
    files = [file for file in service.day_files(conn, day['id'])
             if service.batch_that_opened(file, opened[day['id']]) is not None]
    return render_template('course_delivery/student_day.html', course=course, day=day, files=files, student=student)


@course_delivery_bp.get('/student/course-days/<int:course_id>/reference')
@_student_page
def student_reference(conn, institute_id, student, course_id):
    course, opened, _ = _student_course(conn, institute_id, student, course_id)
    if not opened or not course['student_reference']:
        abort(404)
    return render_template('course_delivery/student_reference.html', course=course, student=student)


@course_delivery_bp.get('/student/course-days/<int:course_id>/file/<int:file_id>')
@_student_page
def student_file(conn, institute_id, student, course_id, file_id):
    _, opened, _ = _student_course(conn, institute_id, student, course_id)
    file = service.get_file(conn, course_id, file_id)
    batch_id = service.batch_that_opened(file, opened.get(file['day_id'], {})) if file else None
    if batch_id is None:
        abort(404)
    response = _send(file)
    service.log_download(conn, institute_id, file, batch_id, student_id=student['id'])
    conn.commit()
    return response


# ---------------------------------------------------------------- trainer pages

def _batch(conn, institute_id, user, batch_id, course_id):
    rows = service.trainer_batches(conn, institute_id, user, batch_id, course_id)
    if not rows:
        abort(404)
    return rows[0]


def _trainer_day(conn, course_id, number):
    day = service.get_day(conn, course_id, number, 'trainer_json')
    if not day:
        abort(404)
    return day


@course_delivery_bp.get('/course-delivery')
@_staff_page()
def batches(conn, institute_id, user):
    return render_template('course_delivery/batches.html', user=user,
                           batches=service.trainer_batches(conn, institute_id, user))


@course_delivery_bp.get('/course-delivery/batch/<int:batch_id>')
@_staff_page()
def batch_courses(conn, institute_id, user, batch_id):
    """Open the course of one batch, or explain that it is an old course."""
    batch = service.get_batch(conn, institute_id, user, batch_id)
    if not batch:
        abort(404)
    rows = service.trainer_batches(conn, institute_id, user, batch_id)
    if len(rows) == 1:
        return redirect(url_for('course_delivery.trainer_course', batch_id=batch_id, course_id=rows[0]['course_id']))
    if rows:
        return render_template('course_delivery/batches.html', user=user, batches=rows)
    return render_template('course_delivery/old_batch.html', batch=batch)


@course_delivery_bp.get('/course-delivery/batch/<int:batch_id>/course/<int:course_id>')
@_staff_page()
def trainer_course(conn, institute_id, user, batch_id, course_id):
    batch = _batch(conn, institute_id, user, batch_id, course_id)
    course = service.get_course(conn, institute_id, course_id)
    return render_template('course_delivery/trainer_course.html', batch=batch, days=service.list_days(conn, course_id),
                           opened=service.open_days(conn, batch_id, course_id),
                           has_reference=bool(json.loads(course['trainer_reference'] or '[]')))


@course_delivery_bp.get('/course-delivery/batch/<int:batch_id>/course/<int:course_id>/day/<int:number>')
@_staff_page()
def trainer_day(conn, institute_id, user, batch_id, course_id, number):
    batch = _batch(conn, institute_id, user, batch_id, course_id)
    day = _trainer_day(conn, course_id, number)
    tab = request.args.get('tab', 'show')
    if tab not in TABS:
        abort(404)
    # Only the chosen tab is sent, so answers are not in the page while the trainer shows their screen.
    key = {'show': 'show_to_class', 'notes': 'my_notes', 'answers': 'answers'}.get(tab)
    sections = json.loads(day['trainer_json'])[key] if key else []
    if tab in ('notes', 'answers'):
        service.log_trainer_view(conn, institute_id, user['id'], batch_id, course_id, day['id'], tab)
        conn.commit()
    return render_template('course_delivery/trainer_day.html', batch=batch, day=day, tab=tab, tabs=TABS,
                           sections=sections, user=user, now=service.now_text(),
                           days=service.list_days(conn, course_id), files=service.day_files(conn, day['id']),
                           live=service.live_openings(conn, batch_id, day['id']))


@course_delivery_bp.get('/course-delivery/batch/<int:batch_id>/course/<int:course_id>/day/<int:number>/class')
@_staff_page()
def class_window(conn, institute_id, user, batch_id, course_id, number):
    _batch(conn, institute_id, user, batch_id, course_id)
    day = _trainer_day(conn, course_id, number)
    return render_template('course_delivery/class_window.html', number=day['day_number'], title=day['title'],
                           sections=json.loads(day['trainer_json'])['show_to_class'])


@course_delivery_bp.get('/course-delivery/batch/<int:batch_id>/course/<int:course_id>/reference')
@_staff_page()
def trainer_reference(conn, institute_id, user, batch_id, course_id):
    batch = _batch(conn, institute_id, user, batch_id, course_id)
    sections = json.loads(service.get_course(conn, institute_id, course_id)['trainer_reference'] or '[]')
    if not sections:
        abort(404)
    service.log_trainer_view(conn, institute_id, user['id'], batch_id, course_id, None, 'reference')
    conn.commit()
    return render_template('course_delivery/trainer_reference.html', batch=batch, sections=sections, user=user,
                           now=service.now_text())


@course_delivery_bp.get('/course-delivery/batch/<int:batch_id>/course/<int:course_id>/file/<int:file_id>')
@_staff_page()
def trainer_file(conn, institute_id, user, batch_id, course_id, file_id):
    _batch(conn, institute_id, user, batch_id, course_id)
    file = service.get_file(conn, course_id, file_id)
    if not file:
        abort(404)
    response = _send(file)
    service.log_download(conn, institute_id, file, batch_id, user_id=user['id'])
    conn.commit()
    return response


@course_delivery_bp.post('/course-delivery/batch/<int:batch_id>/course/<int:course_id>/day/<int:number>/<action>')
@_staff_page()
def change_opening(conn, institute_id, user, batch_id, course_id, number, action):
    """Open or close the day (no file_id), or one by_trainer file of it."""
    batch = _batch(conn, institute_id, user, batch_id, course_id)
    day = _trainer_day(conn, course_id, number)
    file, file_id = None, 0
    if 'file_id' in request.form:
        file = service.get_file(conn, course_id, request.form.get('file_id', type=int))
        if not file or file['day_id'] != day['id'] or file['opens'] != 'by_trainer':
            abort(404)
        file_id = file['id']
    what = file['file_name'] if file else f'Day {number}'
    if action == 'open':
        if file and 0 not in service.live_openings(conn, batch_id, day['id']):
            flash(f'Open Day {number} first.', 'warning')
        else:
            service.open_part(conn, institute_id, batch_id, day['id'], file_id, user['id'])
            flash(f'{what} is open for {batch["batch_name"]}.', 'success')
    elif action == 'close':
        service.close_part(conn, batch_id, day['id'], file_id, user['id'])
        flash(f'{what} is closed for {batch["batch_name"]}.', 'success')
    else:
        abort(404)
    log_activity(user['id'], batch['branch_id'], action, 'course_delivery', day['id'],
                 f'{action.title()} {what} for batch {batch_id}', conn=conn, institute_id=institute_id)
    conn.commit()
    return redirect(url_for('course_delivery.trainer_day', batch_id=batch_id, course_id=course_id, number=number))


# ---------------------------------------------------------------- import (admin)

@course_delivery_bp.route('/course-delivery/import', methods=['GET', 'POST'])
@_staff_page(admin_only=True)
def import_package(conn, institute_id, user):
    if request.method == 'POST':
        program = service.get_program(conn, institute_id, request.form.get('program_id', type=int))
        upload = request.files.get('package')
        try:
            if not program:
                raise PackageError('Choose a program.')
            if not upload or not upload.filename.lower().endswith('.zip'):
                raise PackageError('Choose the course package zip.')
            import_id = service.stage_import(conn, get_storage_service(), institute_id, program['id'], user['id'],
                                             upload.stream.read(MAX_PACKAGE_BYTES + 1))
            return redirect(url_for('course_delivery.import_summary', import_id=import_id))
        except (PackageError, SubscriptionError) as exc:
            flash(f'Nothing was imported. {exc}', 'danger')
    programs = service.list_programs(conn, institute_id)
    return render_template('course_delivery/import.html', programs=programs,
                           old_programs={p['id'] for p in programs if service.old_content(conn, p['id'])},
                           courses={c['program_id']: c for c in service.list_courses(conn, institute_id)},
                           max_mb=MAX_PACKAGE_BYTES // MB)


def _pending(conn, institute_id, import_id):
    pending = service.get_pending_import(conn, institute_id, import_id)
    if not pending:
        abort(404)
    return pending


@course_delivery_bp.get('/course-delivery/import/<int:import_id>')
@_staff_page(admin_only=True)
def import_summary(conn, institute_id, user, import_id):
    pending = _pending(conn, institute_id, import_id)
    try:
        package = service.load_staged_package(get_storage_service(), pending)
    except PackageError as exc:
        flash(str(exc), 'danger')
        return redirect(url_for('course_delivery.import_package'))
    current = next((c for c in service.list_courses(conn, institute_id) if c['program_id'] == pending['program_id']), None)
    numbers = {day['number'] for day in package.days}
    removed = [day for day in service.list_days(conn, current['id']) if day['day_number'] not in numbers] if current else []
    return render_template('course_delivery/import_summary.html', pending=pending, package=package,
                           old_chapters=service.switches_old_course(conn, pending),
                           current=current, removed=removed)


@course_delivery_bp.post('/course-delivery/import/<int:import_id>/<action>')
@_staff_page(admin_only=True)
def finish_import(conn, institute_id, user, import_id, action):
    pending = _pending(conn, institute_id, import_id)
    if action not in ('confirm', 'cancel'):
        abort(404)
    try:
        if action == 'cancel':
            service.cancel_import(conn, get_storage_service(), pending)
            flash('The import was cancelled. Nothing changed.', 'info')
        else:
            service.confirm_import(conn, get_storage_service(), pending, user['id'], 'switch_old' in request.form)
            log_activity(user['id'], user['branch_id'], 'import', 'course_delivery', import_id,
                         f'Imported a course package for program {pending["program_id"]}', institute_id=institute_id)
            flash('The course was imported.', 'success')
    except (PackageError, SubscriptionError) as exc:
        flash(f'Nothing was imported. {exc}', 'danger')
        if service.get_pending_import(conn, institute_id, import_id):
            return redirect(url_for('course_delivery.import_summary', import_id=import_id))
    return redirect(url_for('course_delivery.import_package'))


@course_delivery_bp.route('/course-delivery/course/<int:course_id>/remove', methods=['GET', 'POST'])
@_staff_page(admin_only=True)
def remove_course(conn, institute_id, user, course_id):
    """Show what removing a package does, and do it only after the admin confirms."""
    course = service.get_course(conn, institute_id, course_id)
    if not course:
        abort(404)
    if request.method == 'POST':
        service.remove_course(conn, get_storage_service(), course, user['id'])
        log_activity(user['id'], user['branch_id'], 'remove', 'course_delivery', course_id,
                     f'Removed the course package of program {course["program_id"]}', institute_id=institute_id)
        flash(f'The package of {course["title"]} was removed. The program uses the old pages again.', 'success')
        return redirect(url_for('course_delivery.import_package'))
    return render_template('course_delivery/remove_course.html', course=course,
                           program=service.get_program(conn, institute_id, course['program_id']),
                           days=service.list_days(conn, course_id), old_chapters=service.old_content(conn, course['program_id']),
                           batches=[row for row in service.trainer_batches(conn, institute_id, user) if row['course_id'] == course_id])
