"""Exercise the public contract and staff visibility through the real routes."""
from contextlib import closing
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re
import secrets

from flask_wtf.csrf import generate_csrf
from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader
import pytest

import db
from modules.attendance import routes as attendance
from modules.website import batches_api
from mysql_fixture import mysql_server
from ops import website_batch_keys
from services import website_batches
from services.website_enquiries import hash_key
from test_website_enquiry_api import app, database, keys, payload, post, rows

ENDPOINT = '/api/v1/website-batches'
ATTENDANCE = '/attendance/batches'
PUBLIC_FIELDS = {'course', 'branch', 'start_date', 'end_date', 'start_time', 'end_time'}


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        # It is already 11 January in Kolkata, but still 10 January in UTC.
        return datetime(2027, 1, 10, 19, 0, tzinfo=timezone.utc).astimezone(tz)


def ddl(conn, sql):
    with_cursor = getattr(conn, '_conn', conn).cursor()
    try:
        with_cursor.execute(sql)
    finally:
        with_cursor.close()


@pytest.fixture
def schedule_db(app, database, monkeypatch):
    monkeypatch.setattr(batches_api, 'get_conn', database)
    monkeypatch.setattr(batches_api, 'datetime', Clock)
    with closing(database()) as conn:
        mysql = hasattr(conn, '_conn')
        ddl(conn, """CREATE TABLE branches (id INT PRIMARY KEY, institute_id INT NOT NULL,
            branch_name VARCHAR(80), is_active INT, opening_time VARCHAR(5), closing_time VARCHAR(5))""")
        ddl(conn, """CREATE TABLE courses (id INT PRIMARY KEY, institute_id INT NOT NULL,
            course_name VARCHAR(80), is_active INT)""")
        batch_id = 'INT AUTO_INCREMENT PRIMARY KEY' if mysql else 'INTEGER PRIMARY KEY'
        ddl(conn, f"""CREATE TABLE batches (id {batch_id}, batch_name VARCHAR(80),
            branch_id INT, course_id INT, start_date VARCHAR(20), end_date VARCHAR(20),
            start_time VARCHAR(20), end_time VARCHAR(20), status VARCHAR(20), trainer_id INT,
            created_at VARCHAR(40), updated_at VARCHAR(40))""")
        ddl(conn, """CREATE TABLE student_batches (batch_id INT, status VARCHAR(20))""")
        ddl(conn, """CREATE TABLE activity_logs (
            institute_id INT, user_id INT, branch_id INT, action_type VARCHAR(20),
            module_name VARCHAR(40), record_id INT, description VARCHAR(120), created_at VARCHAR(40))""")
        for column in ('branch_id INT', 'can_view_all_branches INT', 'role VARCHAR(20)', 'full_name VARCHAR(80)'):
            ddl(conn, f'ALTER TABLE users ADD COLUMN {column}')
        conn.execute("""INSERT INTO branches VALUES (1,7,'Main Branch',1,'08:00','20:00'),
                     (2,7,'Second Branch',1,'08:00','20:00'),(3,8,'Foreign Branch',1,'08:00','20:00'),
                     (4,7,'Inactive Branch',0,'08:00','20:00')""")
        conn.execute("""INSERT INTO courses VALUES (1,7,'Demo Course',1),(2,8,'Foreign Course',1),
                     (3,7,'Inactive Course',0)""")
        conn.execute("""UPDATE users SET branch_id=1, can_view_all_branches=0,
                     role='staff', full_name='Demo Staff' WHERE id=14""")
        conn.execute("""UPDATE users SET branch_id=1, can_view_all_branches=1,
                     role='admin', full_name='Demo Admin' WHERE id=12""")
        if mysql:
            migration = Path('migrations/20270101_website_batches.sql').read_text(encoding='utf-8')
            sql = '\n'.join(line for line in migration.splitlines() if not line.startswith('--'))
            for statement in sql.split(';'):
                if statement.strip():
                    ddl(conn, statement)
        else:
            website_batches.init_sqlite_schema(conn)
            website_batches.init_sqlite_schema(conn)
        conn.commit()
    return database


@pytest.fixture
def batch_keys(schedule_db):
    result = {name: secrets.token_urlsafe(32) for name in ('primary', 'foreign', 'revoked', 'inactive')}
    with closing(schedule_db()) as conn:
        for name, institute, active, revoked in (
            ('primary', 7, 1, None), ('foreign', 8, 1, None),
            ('revoked', 7, 1, '2027-01-01'), ('inactive', 7, 0, None),
        ):
            conn.execute("""INSERT INTO website_batch_api_keys
                            (institute_id,label,key_hash,is_active,created_at,revoked_at)
                            VALUES (?,?,?,?,?,?)""",
                         (institute, name, hash_key(result[name]), active, '2027-01-01', revoked))
        conn.commit()
    return result


def add_batch(conn, batch_id, *, branch=1, course=1, start='2027-01-11', end='2027-01-15',
              start_time='10:00', end_time='12:00', status='active', shown=True, institute=7):
    conn.execute("""INSERT INTO batches
        (id,batch_name,branch_id,course_id,start_date,end_date,start_time,end_time,status,trainer_id)
        VALUES (?,?,?,?,?,?,?,?,?,14)""",
        (batch_id, f'Internal label {batch_id}', branch, course, start, end, start_time, end_time, status))
    if shown is not None:
        conn.execute("""INSERT INTO website_batches
                        (institute_id,batch_id,show_on_website,created_at,updated_at)
                        VALUES (?,?,?,'2027-01-01','2027-01-01')""", (institute, batch_id, int(shown)))


def get(app, key, *, path=ENDPOINT, scheme='https', address='192.0.2.12'):
    headers = {'Authorization': 'Bearer ' + key} if key is not None else {}
    return app.test_client().get(path, base_url=f'{scheme}://schedule.invalid',
                                 headers=headers, environ_overrides={'REMOTE_ADDR': address})


def test_public_schedule_filters_and_has_exact_schema(app, schedule_db, batch_keys):
    with closing(schedule_db()) as conn:
        add_batch(conn, 1, start='2027-01-12')                       # planned
        add_batch(conn, 2, start_time='08:00')                      # starts today
        add_batch(conn, 3, start='2027-01-01', end='2027-01-11')     # ends today
        add_batch(conn, 4, start='2027-01-01', end='2027-01-10')
        add_batch(conn, 5, status='cancelled')
        add_batch(conn, 6, status='completed')
        add_batch(conn, 7, shown=False)
        add_batch(conn, 8, shown=None)
        add_batch(conn, 9, course=3)
        add_batch(conn, 10, branch=4)
        add_batch(conn, 11, branch=3, course=2, institute=8)
        add_batch(conn, 12, branch=3, course=1)                      # cross-tenant branch
        add_batch(conn, 13, branch=1, course=2)                      # cross-tenant course
        add_batch(conn, 14, institute=8)                             # mis-owned visibility row
        for batch_id, invalid in enumerate((
            {'start': None}, {'start': '2027-02-31'}, {'end': ''}, {'end': '2027-02-30'},
            {'start_time': None}, {'start_time': '25:00'}, {'end_time': ''}, {'end_time': '12:60'},
            {'end': '2027-01-11', 'start': '2027-01-12'}, {'start_time': '8:00'},
        ), 15):
            add_batch(conn, batch_id, **invalid)
        add_batch(conn, 30, start='2027-01-12', start_time='09:00')
        conn.commit()

    response = get(app, batch_keys['primary'], path=ENDPOINT + '?institute_id=8')
    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    assert set(response.json) == {'generated_at', 'batches'}
    assert response.json['generated_at'] == '2027-01-11T00:30:00+05:30'
    items = response.json['batches']
    assert [(item['start_date'], item['start_time'], item['end_date']) for item in items] == [
        ('2027-01-01', '10:00', '2027-01-11'),
        ('2027-01-11', '08:00', '2027-01-15'),
        ('2027-01-12', '09:00', '2027-01-15'),
        ('2027-01-12', '10:00', '2027-01-15'),
    ]
    for item in items:
        assert set(item) == PUBLIC_FIELDS
        assert (item['course'], item['branch'], item['end_time']) == ('Demo Course', 'Main Branch', '12:00')
    foreign = get(app, batch_keys['foreign'], path=ENDPOINT + '?institute_id=7')
    assert [item['course'] for item in foreign.json['batches']] == ['Foreign Course']
    assert rows(schedule_db, 'SELECT status FROM batches WHERE id=4') == [{'status': 'active'}]
    assert rows(schedule_db, 'SELECT * FROM activity_logs') == []


def test_empty_keys_are_isolated_and_enquiry_post_unchanged(app, batch_keys, keys, payload):
    for key in (None, 'too-short', secrets.token_urlsafe(32), batch_keys['revoked'],
                batch_keys['inactive'], keys['primary']):
        response = get(app, key)
        assert (response.status_code, response.json) == (401, {'error': 'unauthorized'})
        assert response.headers['Cache-Control'] == 'no-store'
        assert response.headers['WWW-Authenticate'] == 'Bearer'
    assert get(app, batch_keys['primary']).json == {
        'generated_at': '2027-01-11T00:30:00+05:30', 'batches': [],
    }
    assert post(app, batch_keys['primary'], payload).status_code == 401
    enquiry = post(app, keys['primary'], payload)
    assert (enquiry.status_code, enquiry.json) == (201, {'status': 'created'})
    assert post(app, keys['primary'], payload).json == {'status': 'already_received'}
    insecure = get(app, batch_keys['primary'], scheme='http')
    assert (insecure.status_code, insecure.json) == (400, {'error': 'https_required'})
    assert 'OPTIONS' not in next(rule for rule in app.url_map.iter_rules() if rule.rule == ENDPOINT).methods


def test_rate_limit_hides_private_values(app, batch_keys, caplog):
    address, key = '192.0.2.44', batch_keys['primary']
    with caplog.at_level(logging.INFO):
        for _ in range(30):
            assert get(app, key, address=address).status_code == 200
        limited = get(app, key, address=address)
    assert (limited.status_code, limited.json) == (429, {'error': 'rate_limited'})
    assert limited.headers['Cache-Control'] == 'no-store'
    assert get(app, key, address='192.0.2.45').status_code == 200
    assert address not in caplog.text and key not in caplog.text


def test_unexpected_db_error_is_sanitized(app, batch_keys, monkeypatch, caplog):
    private = 'driver diagnostics ' + batch_keys['primary']

    def fail():
        raise RuntimeError(private)

    monkeypatch.setattr(batches_api, 'get_conn', fail)
    response = get(app, batch_keys['primary'])
    assert (response.status_code, response.json) == (503, {'error': 'unavailable'})
    assert response.headers['Cache-Control'] == 'no-store'
    assert private not in caplog.text and private not in response.text


@pytest.fixture
def staff(app, schedule_db, monkeypatch):
    app.config['TENANT_RESOLUTION_MODE'] = 'off'
    app.register_blueprint(attendance.attendance_bp, url_prefix='/attendance')
    app.add_url_rule('/login', endpoint='core.login', view_func=lambda: '')
    app.add_url_rule('/test-csrf', view_func=generate_csrf)
    app.jinja_loader = ChoiceLoader([DictLoader({'base.html': '''
        {% with messages = get_flashed_messages() %}{{ messages|join(' ') }}{% endwith %}
        {% block title %}{% endblock %}{% block content %}{% endblock %}
    '''}), FileSystemLoader(str(Path(__file__).resolve().parents[1] / 'templates'))])
    app.jinja_env.globals['company'] = {'company_short_name': 'Test ERP'}
    app.jinja_env.filters.update(format_date=str, format_datetime=str, format_time=str)
    monkeypatch.setattr(attendance, 'get_conn', schedule_db)
    monkeypatch.setattr(db, 'get_conn', schedule_db)
    monkeypatch.setattr(attendance, 'batch_syllabus_progress', lambda _conn, _inst, ids: {
        batch_id: {'total_topics': 0, 'completed_topics': 0, 'percent': 0.0} for batch_id in ids
    })
    monkeypatch.setattr(attendance, 'get_current_institute_id', lambda **_: 7)
    client = app.test_client()
    with client.session_transaction() as session:
        session.update(user_id=14, institute_id=7, role='staff')
    return client, client.get('/test-csrf').text


def schedule_form(branch=1):
    return dict(batch_name='Synthetic cohort', branch_id=str(branch), course_id='1', trainer_id='14',
                start_date='2099-01-12', end_date='2099-01-20', start_time='10:00', end_time='12:00')


def checkbox(response):
    match = re.search(r'<input[^>]*id="show_on_website"[^>]*>', response.text)
    assert response.status_code == 200 and match
    return match[0]


def batch_columns(conn):
    sql = 'SHOW COLUMNS FROM batches' if hasattr(conn, '_conn') else 'PRAGMA table_info(batches)'
    field = 'Field' if hasattr(conn, '_conn') else 'name'
    return {row[field] for row in conn.execute(sql).fetchall()}


def test_default_create_toggle_badge_and_audit(staff, schedule_db):
    client, token = staff
    with closing(schedule_db()) as conn:
        add_batch(conn, 1, start='2099-01-12', end='2099-01-20', shown=None)
        conn.commit()
        initial_columns = batch_columns(conn)
    assert initial_columns == {'id','batch_name','course_id','branch_id','start_date','end_date',
                               'start_time','end_time','status','trainer_id','created_at','updated_at'}
    assert 'checked' not in checkbox(client.get(ATTENDANCE + '/new'))
    assert 'checked' not in checkbox(client.get(ATTENDANCE + '/1/edit'))
    assert 'Show on website enabled' not in client.get(ATTENDANCE).text

    assert client.post(ATTENDANCE + '/new', data=dict(schedule_form(), csrf_token=token)).status_code == 302
    response = client.post(ATTENDANCE + '/new', data=dict(schedule_form(), csrf_token=token, show_on_website='1'))
    assert response.status_code == 302 and response.location == ATTENDANCE + '/3'
    assert rows(schedule_db, 'SELECT batch_id, show_on_website FROM website_batches') == [
        {'batch_id': 3, 'show_on_website': 1},
    ]
    assert 'checked' in checkbox(client.get(ATTENDANCE + '/3/edit'))
    assert 'Show on website enabled' in client.get(ATTENDANCE).text

    before = rows(schedule_db, 'SELECT * FROM batches WHERE id=3')
    url = ATTENDANCE + '/3/website-visibility'
    assert client.post(url).status_code == 400  # CSRF
    for _ in range(2):
        response = client.post(url, data={'csrf_token': token})
        assert response.status_code == 302 and response.location == ATTENDANCE + '/3/edit'
    assert rows(schedule_db, 'SELECT * FROM batches WHERE id=3') == before
    assert 'checked' not in checkbox(client.get(ATTENDANCE + '/3/edit'))
    assert 'Show on website enabled' not in client.get(ATTENDANCE).text
    assert rows(schedule_db, """SELECT user_id,record_id,description FROM activity_logs
                               WHERE action_type='UPDATE' ORDER BY description""") == [
        {'user_id': 14, 'record_id': 3, 'description': 'Show on website: off -> on'},
        {'user_id': 14, 'record_id': 3, 'description': 'Show on website: on -> off'},
    ]
    with closing(schedule_db()) as conn:
        assert batch_columns(conn) == initial_columns


def test_edit_visibility_permissions_match_batch_branch(staff, schedule_db):
    client, token = staff
    with closing(schedule_db()) as conn:
        add_batch(conn, 1, branch=2, shown=None)
        add_batch(conn, 2, branch=3, course=2, shown=None)
        add_batch(conn, 3, branch=1, course=2, shown=None)
        conn.commit()
    assert client.post(ATTENDANCE + '/new', data=dict(schedule_form(branch=2), csrf_token=token,
                                                     show_on_website='1')).status_code == 403
    assert client.post(ATTENDANCE + '/new', data=dict(schedule_form(branch=3), csrf_token=token,
                                                     show_on_website='1')).status_code == 400
    for batch_id in (1, 2):
        assert client.get(f'{ATTENDANCE}/{batch_id}/edit').location == ATTENDANCE
        response = client.post(f'{ATTENDANCE}/{batch_id}/website-visibility',
                               data={'csrf_token': token, 'show_on_website': '1'})
        assert response.location == ATTENDANCE
    client.post(ATTENDANCE + '/3/website-visibility', data={'csrf_token': token, 'show_on_website': '1'})
    assert rows(schedule_db, 'SELECT * FROM website_batches') == []
    assert rows(schedule_db, 'SELECT * FROM activity_logs') == []
    with client.session_transaction() as session:
        session.update(user_id=12, role='admin')
    response = client.post(ATTENDANCE + '/1/website-visibility',
                           data={'csrf_token': token, 'show_on_website': '1'})
    assert response.location == ATTENDANCE + '/1/edit'
    assert rows(schedule_db, 'SELECT batch_id, updated_by FROM website_batches') == [
        {'batch_id': 1, 'updated_by': 12},
    ]
    assert client.post(ATTENDANCE + '/2/website-visibility',
                       data={'csrf_token': token, 'show_on_website': '1'}).location == ATTENDANCE


def test_visibility_write_rolls_back_if_audit_insert_fails(staff, schedule_db):
    client, token = staff
    with closing(schedule_db()) as conn:
        add_batch(conn, 1, shown=None)
        ddl(conn, 'DROP TABLE activity_logs')
        conn.commit()
    posted = client.post(ATTENDANCE + '/1/website-visibility',
                         data={'csrf_token': token, 'show_on_website': '1'})
    assert posted.location == ATTENDANCE + '/1/edit'
    assert rows(schedule_db, 'SELECT * FROM website_batches') == []
    assert 'Could not save website visibility' in client.get(posted.location).text


def test_pending_migration_is_safe_for_forms_and_api(app, staff, schedule_db, batch_keys, caplog):
    client, token = staff
    with closing(schedule_db()) as conn:
        add_batch(conn, 1, shown=None, start='2099-01-12', end='2099-01-20')
        ddl(conn, 'DROP TABLE website_batches')
        ddl(conn, 'DROP TABLE website_batch_api_keys')
        conn.commit()
    for path in ('/new', '/1/edit'):
        control = checkbox(client.get(ATTENDANCE + path))
        assert 'checked' not in control and 'disabled' in control
    assert 'Show on website enabled' not in client.get(ATTENDANCE).text
    response = client.post(ATTENDANCE + '/new',
                           data=dict(schedule_form(), csrf_token=token, show_on_website='1'))
    assert response.status_code == 302 and response.location == ATTENDANCE + '/2'
    result = get(app, batch_keys['primary'])
    assert (result.status_code, result.json) == (503, {'error': 'unavailable'})
    assert result.headers['Cache-Control'] == 'no-store'
    assert 'no such table' not in caplog.text


def test_offline_key_handoff_has_hash_and_quiet_stdout(tmp_path, monkeypatch, capsys):
    path = tmp_path / 'private.json'
    # The existing private path and writer enforce POSIX permissions. Exercise
    # the generator independently so the key contract also runs on Windows.
    monkeypatch.setattr(website_batch_keys, 'private_destination', lambda value: value)
    monkeypatch.setattr(website_batch_keys, 'write_handoff',
                        lambda target, values: target.write_text(json.dumps(values), encoding='utf-8'))
    website_batch_keys.main(['--institute-id', '7', '--label', 'Synthetic worker', '--out', str(path),
                             '--rotate-key-id', '2'])
    saved = json.loads(path.read_text(encoding='utf-8'))
    assert saved['institute_id'] == 7 and saved['replaces_key_id'] == 2
    assert len(saved['key']) == 43 and saved['key_hash'] == hash_key(saved['key'])
    assert saved['key'] not in capsys.readouterr().out
