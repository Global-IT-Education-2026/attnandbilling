"""Try the course delivery pages on this computer with invented data only.

    python scripts/course_delivery_demo.py

It makes a new temporary folder with its own SQLite database and files, and never
reads .env, a configured database or cloud storage. Stop it with Ctrl+C.
tests/test_course_delivery.py uses the same invented data.
"""
from contextlib import closing, redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PORT = int(os.environ.get('DEMO_PORT', 5077))
HOST = 'demo.localhost'
OTHER_HOST = 'other.localhost'
# Invented logins for the temporary database only.
PASSWORD = f'demo-{secrets.randbelow(10**6):06d}'  # new at each start, and printed in the window
STAFF = {31: 'demo-admin', 32: 'demo-trainer', 33: 'demo-trainer-two', 34: 'other-admin'}
STUDENTS = {1: 'DEMO-001', 2: 'DEMO-002', 3: 'DEMO-003', 4: 'OTHER-001', 5: 'DEMO-005'}


def make_zip(files):
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def sample_files(days=3):
    """Return an invented course package as {path: content}; package.json is a dict."""
    files = {'student/reference.html': '<h2>Shortcuts</h2><p>Ctrl+S saves the file.</p>',
             'trainer/reference.json': json.dumps([{'title': 'Room plan', 'html': '<p>TRAINER-REFERENCE</p>'}])}
    manifest = {'format': 1, 'course': 'Demo Office Course', 'days': [],
                'student_reference': 'student/reference.html', 'trainer_reference': 'trainer/reference.json'}
    for number in range(1, days + 1):
        files[f'student/day-{number:02}.html'] = (
            f'<h2>Notes of day {number}</h2><p>STUDENT-NOTES-{number}</p><p class="check">Check the total.</p>'
            '<table><thead><tr><th>Item</th><th style="text-align:right">Price</th></tr></thead>'
            '<tbody><tr><td>Pen</td><td style="text-align:right">10</td></tr></tbody></table>')
        files[f'trainer/day-{number:02}.json'] = json.dumps({
            'show_to_class': [{'title': 'Today', 'html': f'<p>CLASS-{number}</p>'},
                              {'title': 'Task', 'html': '<ol start="3"><li>Open the sheet</li></ol>'}],
            'my_notes': [{'title': 'Plan', 'html': f'<p>MYNOTES-{number}</p>'}],
            'answers': [{'title': 'Result', 'html': f'<p>ANSWERS-{number}</p>'}]})
        files[f'downloads/Practice_{number}.zip'] = make_zip({'Practice/Sheet.xlsx': b'invented', 'Practice/पाठ.pdf': b'x'})
        files[f'downloads/Check_{number}.pdf'] = b'invented check sheet'
        files[f'downloads/Extra_{number}.xlsx'] = b'invented extra sheet'
        manifest['days'].append({
            'day': number, 'title': f'Demo day {number}', 'book_page': number + 6,
            'notes': f'student/day-{number:02}.html', 'trainer': f'trainer/day-{number:02}.json',
            'files': [
                {'path': f'downloads/Practice_{number}.zip', 'name': f'Practice_{number}.zip', 'opens': 'with_day'},
                {'path': f'downloads/Check_{number}.pdf', 'name': f'Check_{number}.pdf', 'opens': 'by_trainer',
                 'when': 'When the register is finished'},
                {'path': f'downloads/Extra_{number}.xlsx', 'name': f'Extra_{number}.xlsx', 'opens': 'by_trainer',
                 'when': 'At the start of Hour 2'}]})
    files['package.json'] = manifest
    return files


def build_package(files):
    return make_zip({name: json.dumps(data) if name == 'package.json' else data for name, data in files.items()})


class LiveLikeSqlite:
    """sqlite3 for db.py, with the dict rows of the live MySQL site that the login pages need."""

    def __getattr__(self, name):
        return getattr(sqlite3, name)

    @staticmethod
    def Row(cursor, row):
        from db import MySQLRow
        return MySQLRow(zip((column[0] for column in cursor.description), row))


def isolate(folder, replace=setattr):
    """Point every configured database and file store at one temporary folder."""
    from config import Config
    import db
    from modules.notifications import database as notification_db
    from services import storage
    from services.tenant_context import clear_tenant_cache

    path = str(Path(folder) / 'course-delivery-demo.db')
    replace(Config, 'DB_TYPE', 'sqlite')
    replace(Config, 'STORAGE_PROVIDER', 'local')
    replace(Config, 'APP_ENV', 'testing')
    replace(Config, 'SESSION_COOKIE_SECURE', False)
    replace(Config, 'SQLALCHEMY_DATABASE_URI', f'sqlite:///{Path(path).as_posix()}')
    replace(db, 'DB_PATH', path)
    replace(db, 'sqlite3', LiveLikeSqlite())
    replace(notification_db, 'DB_PATH', path)
    replace(notification_db, '_engine', None)
    # The storage quota uses MySQL-only SQL, so the temporary SQLite copy skips it.
    replace(storage, '_storage_write_guard', lambda path, data, transaction_conn=None: (db.get_conn(), 1, len(data), True))
    replace(storage, '_commit_storage_write', lambda conn, *args, **kwargs: conn.close())
    replace(storage, '_remove_storage_record', lambda path: None)
    provider = storage.LocalStorageProvider()
    provider.base_dir = str(folder)
    replace(storage, '_storage_service', provider)
    clear_tenant_cache()
    with closing(db.get_conn()) as conn:
        # SQLite startup backfills this table before creating it, so it must exist, with every column of the live site.
        conn.execute("""CREATE TABLE lms_assignment_submissions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, institute_id INTEGER, assignment_id INTEGER NOT NULL, student_id INTEGER NOT NULL,
            file_path TEXT NOT NULL, original_filename TEXT NOT NULL, feedback TEXT, status TEXT NOT NULL DEFAULT 'submitted',
            review_status TEXT DEFAULT 'submitted', rejection_reason TEXT, is_latest INTEGER NOT NULL DEFAULT 1,
            reviewed_by INTEGER, submitted_at TEXT, reviewed_at TEXT, updated_at TEXT)""")
        conn.commit()


def load_app(name='course_delivery_demo_app'):
    spec = spec_from_file_location(name, ROOT / 'app.py')
    module = module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module.app


def match_live_tables(conn):
    """Add columns that the live site has from its migrations and a new SQLite file does not.

    Without them some old pages fail here, although they work on the live site.
    """
    for table in ('lms_assignments', 'certificates', 'certificate_audit_logs',
                  'expense_categories', 'expenses', 'student_notes'):
        columns = [row['name'] for row in conn.execute(f'PRAGMA table_info({table})').fetchall()]
        if columns and 'institute_id' not in columns:
            conn.execute(f'ALTER TABLE {table} ADD COLUMN institute_id INTEGER DEFAULT 1')
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS lms_rubrics (id INTEGER PRIMARY KEY, name TEXT NOT NULL, description TEXT,
            is_active INTEGER NOT NULL DEFAULT 1, created_by INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT);
        CREATE TABLE IF NOT EXISTS lms_rubric_criteria (id INTEGER PRIMARY KEY, rubric_id INTEGER NOT NULL,
            criterion_name TEXT NOT NULL, description TEXT, max_score REAL NOT NULL, display_order INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS lms_submission_rubric_scores (id INTEGER PRIMARY KEY, submission_id INTEGER NOT NULL,
            criterion_id INTEGER NOT NULL, score REAL NOT NULL, comment TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT, UNIQUE (submission_id, criterion_id));
    """)


def _add(conn, table, columns, *rows):
    marks = ','.join('?' * len(columns.split(',')))
    conn.executemany(f'INSERT INTO {table} ({columns}) VALUES ({marks})', rows)


def seed():
    """The data of the tests: two institutes, five batches and five students."""
    from werkzeug.security import generate_password_hash
    import db

    secret = generate_password_hash(PASSWORD)
    day = '2027-01-01'
    with closing(db.get_conn()) as conn:
        match_live_tables(conn)
        conn.executescript("""
            CREATE TABLE subscription_plans (
                id INTEGER PRIMARY KEY, code TEXT, name TEXT, features_json TEXT,
                branch_limit INTEGER, staff_limit INTEGER, student_limit INTEGER, storage_limit_bytes INTEGER);
            CREATE TABLE institute_subscriptions (
                id INTEGER PRIMARY KEY, institute_id INTEGER, plan_id INTEGER, status TEXT,
                trial_ends_at TEXT, grace_ends_at TEXT, feature_overrides_json TEXT,
                branch_limit_override INTEGER, staff_limit_override INTEGER,
                student_limit_override INTEGER, storage_limit_bytes_override INTEGER);
            INSERT INTO subscription_plans (id, code, name, features_json) VALUES (1, 'demo', 'Demo',
                '{"crm":true,"students":true,"finance":true,"attendance":true,"reports":true,"lms":true,"certificates":true}');
            INSERT INTO institute_subscriptions (id, institute_id, plan_id, status) VALUES (1, 1, 1, 'active'), (2, 2, 1, 'active');
        """)

        def add(table, columns, *rows):
            _add(conn, table, columns, *rows)

        add('institutes', 'id,name,short_name,slug,created_at', (2, 'Other Institute', 'Other', 'other', day))
        add('institute_domains', 'institute_id,hostname,domain_type,status,created_at',
            (1, HOST, 'custom', 'active', day), (2, OTHER_HOST, 'custom', 'active', day))
        add('branches', 'id,institute_id,branch_name,branch_code,created_at',
            (1, 1, 'Demo Main', 'DM', day), (2, 1, 'Demo Second', 'DS', day), (3, 2, 'Other Main', 'OM', day))
        add('users', 'id,institute_id,full_name,username,password_hash,role,branch_id,can_view_all_branches,created_at',
            (31, 1, 'Demo Admin', STAFF[31], secret, 'admin', 1, 1, day),
            (32, 1, 'Demo Trainer', STAFF[32], secret, 'staff', 1, 0, day),
            (33, 1, 'Demo Trainer Two', STAFF[33], secret, 'staff', 2, 0, day),
            (34, 2, 'Other Admin', STAFF[34], secret, 'admin', 3, 1, day))
        add('institute_memberships', 'institute_id,user_id,membership_role,created_at,updated_at',
            (1, 31, 'institute_admin', day, day), (1, 32, 'staff', day, day), (1, 33, 'staff', day, day),
            (2, 34, 'institute_admin', day, day))
        add('courses', 'id,institute_id,course_name,duration,fee,created_at',
            (1, 1, 'Demo Office', '1 month', 1, day), (2, 1, 'Demo Accounts', '1 month', 1, day), (3, 2, 'Other Office', '1 month', 1, day))
        add('lms_programs', 'id,institute_id,course_id,program_name,slug,created_at',
            (1, 1, 1, 'Demo Office Program', 'demo-office', day), (2, 1, 2, 'Demo Accounts Program', 'demo-accounts', day),
            (3, 2, 3, 'Other Program', 'other-program', day))
        add('batches', 'id,batch_name,course_id,branch_id,trainer_id,start_time,end_time,created_at',
            (1, 'Demo Morning', 1, 1, 32, '10:00', '12:00', day), (2, 'Demo Evening', 1, 2, 33, '17:00', '19:00', day),
            (3, 'Demo No Trainer', 1, 1, None, None, None, day), (4, 'Other Batch', 3, 3, 34, None, None, day),
            (5, 'Demo Accounts Batch', 2, 1, 32, None, None, day))
        names = {1: 'Asha Sample', 2: 'Ravi Sample', 3: 'Meena Sample', 4: 'Other Sample', 5: 'Kiran Sample'}
        for student, batch, program, institute in ((1, 1, 1, 1), (2, 2, 1, 1), (3, 1, 1, 1), (4, 4, 3, 2), (5, 5, 2, 1)):
            add('students', 'id,institute_id,student_code,full_name,phone,joined_date,branch_id,password_hash,portal_enabled,created_at',
                (student, institute, STUDENTS[student], names[student], '0000000000', day, 1 if institute == 1 else 3, secret, 1, day))
            add('student_batches', 'student_id,batch_id,joined_on,created_at', (student, batch, day, day))
            add('lms_student_program_access', 'student_id,program_id,batch_id,created_at', (student, program, batch, day))
        # Student 3 has an old unpaid instalment, so the existing fee lock applies.
        add('invoices', 'id,institute_id,invoice_no,student_id,invoice_date,subtotal,total_amount,installment_type,status,created_by,branch_id,created_at',
            (1, 1, 'DEMO-1', 3, '2026-01-01', 100, 100, 'custom', 'unpaid', 31, 1, day))
        add('installment_plans', 'invoice_id,installment_no,due_date,amount_due,created_at', (1, 1, '2026-01-15', 100, day))
        conn.commit()


def seed_demo(packages):
    """The data of the demo: new courses from the packages, one old course, and students with invoices."""
    from datetime import timedelta
    import db
    from modules.course_delivery import service
    from services.storage import get_storage_service

    seed()
    today = service.today_india()
    now = f'{today.isoformat()}T09:00:00'
    past, soon = (today - timedelta(days=30)).isoformat(), (today + timedelta(days=30)).isoformat()
    titles = [service.CoursePackage(data).title for _, data in packages]
    with closing(db.get_conn()) as conn:
        def add(table, columns, *rows):
            _add(conn, table, columns, *rows)

        # Only the three demo students stay. The other rows of seed() are for the tests.
        conn.executescript("""
            DELETE FROM installment_plans; DELETE FROM invoices;
            DELETE FROM student_batches WHERE student_id != 1; DELETE FROM lms_student_program_access WHERE student_id != 1;
            DELETE FROM students WHERE id = 5; DELETE FROM batches WHERE id IN (2, 3);
            UPDATE batches SET batch_name = 'Demo Old Course Batch' WHERE id = 5;
            UPDATE courses SET course_name = 'Demo Old Course', fee = 5000 WHERE id = 2;
            UPDATE lms_programs SET program_name = 'Demo Old Course', slug = 'demo-old-course' WHERE id = 2;
        """)
        conn.execute('UPDATE courses SET course_name = ?, fee = 10000 WHERE id = 1', (titles[0],))
        conn.execute('UPDATE lms_programs SET program_name = ?, is_published = 1 WHERE id = 1', (titles[0],))
        places = [(2, 1, 1), (3, 5, 2)]  # student, batch, program
        if len(titles) > 1:
            add('courses', 'id,institute_id,course_name,duration,fee,created_at', (12, 1, titles[1], '1 month', 10000, now))
            add('lms_programs', 'id,institute_id,course_id,program_name,slug,created_at', (12, 1, 12, titles[1], 'demo-second', now))
            add('batches', 'id,batch_name,course_id,branch_id,trainer_id,start_time,end_time,created_at',
                (12, 'Demo Afternoon', 12, 1, 32, '14:00', '16:00', now))
            places.append((1, 12, 12))
        for student, batch, program in places:
            add('student_batches', 'student_id,batch_id,joined_on,created_at', (student, batch, past, now))
            add('lms_student_program_access', 'student_id,program_id,batch_id,created_at', (student, program, batch, now))

        # One old course with one chapter and two topics, as in the master library.
        add('lms_master_chapters', 'id,institute_id,title,created_at', (1, 1, 'Demo old chapter', now))
        add('lms_master_topics', 'id,institute_id,master_chapter_id,title,topic_order,created_at',
            (1, 1, 1, 'Demo old topic one', 1, now), (2, 1, 1, 'Demo old topic two', 2, now))
        add('lms_program_chapters', 'program_id,master_chapter_id,created_at', (2, 1, now))

        # Invented fees in the ERP's own tables: fee, instalments and the receipt of the first one.
        def invoice(number, student, course, title, parts, paid):
            total = sum(amount for _, amount in parts)
            status = 'paid' if paid == total else 'partially_paid' if paid else 'unpaid'
            add('invoices', 'id,institute_id,invoice_no,student_id,invoice_date,subtotal,total_amount,installment_type,notes,status,created_by,branch_id,created_at',
                (number, 1, f'DEMO-INV-{number}', student, past, total, total, 'custom', 'Demo invoice, not real', status, 31, 1, now))
            add('invoice_items', 'invoice_id,course_id,description,unit_price,line_total,created_at', (number, course, title, total, total, now))
            left = paid
            for part, (due, amount) in enumerate(parts, 1):
                got = min(left, amount)
                left -= got
                add('installment_plans', 'invoice_id,installment_no,due_date,amount_due,amount_paid,status,created_at',
                    (number, part, due, amount, got, 'paid' if got == amount else 'pending', now))
            if paid:
                add('receipts', 'institute_id,receipt_no,invoice_id,receipt_date,amount_received,payment_mode,notes,created_by,created_at',
                    (1, f'DEMO-RCT-{number}', number, past, paid, 'cash', 'Demo receipt, not real', 31, now))

        invoice(1, 1, 1, titles[0], [(past, 5000), (soon, 5000)], 5000)
        invoice(2, 2, 1, titles[0], [(past, 5000), (soon, 5000)], 0)  # overdue, so the fee lock is on
        invoice(3, 3, 2, 'Demo Old Course', [(past, 5000)], 5000)
        conn.commit()

        # The packages go through the normal import, and only Day 1 of the first course is open.
        storage = get_storage_service()
        for program, (_, data) in zip((1, 12), packages):
            pending = service.get_pending_import(conn, 1, service.stage_import(conn, storage, 1, program, 31, data))
            course = service.confirm_import(conn, storage, pending, 31)
            if program == 1:
                service.open_part(conn, 1, 1, service.list_days(conn, course)[0]['id'], 0, 32)
                conn.commit()


def use_demo_address(app):
    """Send 127.0.0.1 and localhost to the demo address, where staff can log in.

    The ERP accepts only the platform owner, not institute staff, on those two addresses.
    """
    def serve(environ, start_response):
        host = environ.get('HTTP_HOST', '').rsplit(':', 1)[0].lower()
        if host in ('127.0.0.1', 'localhost') and environ['REQUEST_METHOD'] == 'GET':
            start_response('302 Found', [('Location', f'http://{HOST}:{PORT}{environ.get("PATH_INFO", "/")}'),
                                         ('Content-Length', '0')])
            return [b'']
        return app(environ, start_response)
    return serve


def login_text(package):
    line = '=' * 64
    return f"""
{line}
THE DEMO IS READY. Invented people and invoices only.
{line}

STAFF LOGIN
  Address:   http://{HOST}:{PORT}/login
  Admin:     {STAFF[31]}
  Trainer:   {STAFF[32]}
  Password:  {PASSWORD}

{'-' * 64}

STUDENT LOGIN
  Address:   http://{HOST}:{PORT}/student/login
  Student1:  {STUDENTS[1]}     (new course, fee paid up to date)
  Student2:  {STUDENTS[2]}     (new course, fee overdue: locked)
  Student3:  {STUDENTS[3]}     (old course, old pages)
  Password:  {PASSWORD}

{'-' * 64}

Type the names in small or capital letters exactly as shown.
Use one normal window for staff and one private window for a student.
Course packages in this demo:
{package}

Keep this window open. Press Ctrl+C here to stop the demo.
{line}
"""


def code_state():
    """The newest change of the files that this demo runs."""
    files = [ROOT / 'app.py', ROOT / 'db.py', Path(__file__)]
    for folder in ('modules', 'services', 'templates'):
        files += [path for path in (ROOT / folder).rglob('*') if path.suffix in ('.py', '.html')]
    return max(path.stat().st_mtime_ns for path in files)


RESTART_NOTE = ('<div role="alert" style="position:fixed;bottom:0;left:0;right:0;z-index:99999;padding:12px;background:#b91c1c;color:#fff;'
                'font:16px sans-serif;text-align:center">The demo program was changed after this demo started. In the PowerShell '
                'window press Ctrl+C and start the demo again.</div>')


def watch_code(app):
    """Load every page now, so that later code changes cannot mix with this run, and show when a restart is needed."""
    app.jinja_env.cache = {}  # keep all templates, not only the last 400
    for name in app.jinja_env.list_templates(extensions=['html']):
        try:
            app.jinja_env.get_template(name)
        except Exception as exc:
            app.logger.warning('The page template %s could not be loaded: %s', name, exc)
    started = code_state()

    @app.after_request
    def note(response):
        if response.mimetype == 'text/html' and not response.direct_passthrough and code_state() != started:
            response.set_data(response.get_data() + RESTART_NOTE.encode())
        return response


def course_packages():
    """The owner's own packages, outside the public repository, or the invented sample."""
    chosen = os.environ.get('COURSE_PACKAGES')
    folders = [Path(chosen)] if chosen else sorted(Path.home().glob('OneDrive/*/course-packages'))
    found = [path for folder in folders for path in sorted(folder.glob('*_Course-Package.zip'))]
    return [(path.name, path.read_bytes()) for path in found[:2]]


def main():
    # Windows lets two programs share a port, so look for a running demo first.
    with closing(socket.socket()) as probe:
        if probe.connect_ex(('127.0.0.1', PORT)) == 0:
            sys.exit(f'Port {PORT} is in use. Another demo is probably running in another window. '
                     'Press Ctrl+C there first, then start this again.')
    os.environ.update(SECRET_KEY=os.urandom(32).hex(), APP_ENV='testing', DB_TYPE='sqlite', STORAGE_PROVIDER='local')
    for name in list(os.environ):
        if name.startswith(('MYSQL_', 'CLOUD_SQL_', 'GCS_', 'CASHFREE_', 'GOOGLE_', 'SMS_')):
            del os.environ[name]
    sys.path.insert(0, str(ROOT))
    folder = Path(tempfile.mkdtemp(prefix='course-delivery-demo-'))
    isolate(folder)
    print('Starting the demo. Please wait about 20 seconds.', flush=True)
    said = StringIO()
    try:
        with redirect_stdout(said):
            app = load_app()
    finally:
        # For a new database the ERP adds a column to three tables just before it creates them, so this is not a fault.
        print(''.join(line for line in said.getvalue().splitlines(True)
                      if not (line.startswith('Warning: Could not add column') and 'no such table' in line)), end='')
    import logging
    errors = logging.FileHandler(folder / 'demo-errors.log', encoding='utf-8')
    errors.setLevel(logging.ERROR)
    logging.getLogger().addHandler(errors)
    packages = course_packages() or [('Invented sample course', build_package(sample_files()))]
    with app.app_context():
        seed_demo(packages)
    watch_code(app)
    from werkzeug.serving import WSGIRequestHandler, make_server

    class QuietHandler(WSGIRequestHandler):
        def log_request(self, *args, **kwargs):
            """No line for each page, so that the logins stay on the screen."""

    server = make_server('127.0.0.1', PORT, use_demo_address(app), threaded=True, request_handler=QuietHandler)
    # Only after the server is ready, so that the logins are the last lines in the window.
    print(login_text('\n'.join(f'  {name}' for name, _ in packages)), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('The demo has stopped.')


if __name__ == '__main__':
    main()
