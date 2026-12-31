"""Exercise the website contract using synthetic records and disposable databases."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
import io
import json
import logging
from pathlib import Path
import secrets
import sqlite3
from uuid import uuid4

from flask import Flask
import pymysql
import pytest

from db import MySQLConnectionWrapper
from extensions import csrf, limiter
from modules.website import enquiry_api, website_bp
from mysql_fixture import mysql_server
from ops import website_enquiry_keys
from services import tenant_context, website_enquiries as intake

ENDPOINT = '/api/v1/website-enquiries'


@pytest.fixture(params=['sqlite', 'mysql'])
def database(request, tmp_path):
    mysql = request.param == 'mysql'
    if mysql:
        options = request.getfixturevalue('mysql_server')
        db_name = 'enquiries_' + uuid4().hex
        with closing(pymysql.connect(**options)) as admin, admin.cursor() as cur:
            cur.execute(f'CREATE DATABASE {db_name}')

        def connect():
            return MySQLConnectionWrapper(pymysql.connect(**options, database=db_name))
    else:
        def connect():
            conn = sqlite3.connect(tmp_path / 'enquiries.db', timeout=10)
            conn.row_factory = sqlite3.Row
            conn.execute('PRAGMA foreign_keys=ON')
            return conn

    with closing(connect()) as conn:
        with closing(getattr(conn, '_conn', conn).cursor()) as schema:
            schema.execute('CREATE TABLE institutes (id BIGINT PRIMARY KEY)')
            schema.execute('CREATE TABLE users (id INT PRIMARY KEY, institute_id BIGINT NOT NULL, is_active INT NOT NULL)')
            schema.execute("""CREATE TABLE institute_memberships (
                institute_id BIGINT NOT NULL, user_id INT NOT NULL, membership_role VARCHAR(40) NOT NULL,
                is_active INT NOT NULL, PRIMARY KEY (institute_id, user_id)
            )""")
            lead_id = 'INT AUTO_INCREMENT PRIMARY KEY' if mysql else 'INTEGER PRIMARY KEY'
            schema.execute(f"""CREATE TABLE leads (id {lead_id}, institute_id INT NOT NULL,
                name VARCHAR(120), phone VARCHAR(255), email VARCHAR(255), interested_courses VARCHAR(255),
                lead_source VARCHAR(40), stage VARCHAR(40), status VARCHAR(40), notes TEXT,
                assigned_to_id INT, next_followup_date VARCHAR(10), created_at VARCHAR(40), updated_at VARCHAR(40))""")
            if mysql:
                migration = Path('migrations/20261230_website_enquiry_intake.sql').read_text(encoding='utf-8')
                sql = '\n'.join(line for line in migration.splitlines() if not line.startswith('--'))
                for statement in sql.split(';'):
                    if statement.strip():
                        schema.execute(statement)
        if not mysql:
            intake.init_sqlite_schema(conn)
            intake.init_sqlite_schema(conn)
        conn.execute('INSERT INTO institutes VALUES (7),(8),(9)')
        conn.execute('INSERT INTO users VALUES (10,8,1),(11,7,0),(12,7,1),(13,8,1),(14,7,1)')
        conn.execute("""INSERT INTO institute_memberships VALUES
            (7,10,'institute_admin',1),(7,11,'institute_admin',1),(7,12,'institute_admin',0),
            (7,14,'institute_admin',1),(8,13,'institute_admin',1),(9,13,'institute_admin',1)""")
        conn.commit()
    yield connect
    if mysql:
        with closing(pymysql.connect(**options)) as admin, admin.cursor() as cur:
            cur.execute(f'DROP DATABASE {db_name}')


@pytest.fixture
def keys(database):
    keys = {label: secrets.token_urlsafe(32) for label in ('primary', 'other', 'ownerless', 'inactive', 'revoked')}
    with closing(database()) as conn:
        for label, institute, active, revoked in (
            ('primary', 7, 1, None), ('other', 8, 1, None), ('ownerless', 9, 1, None),
            ('inactive', 7, 0, None), ('revoked', 7, 1, '2026-12-30'),
        ):
            conn.execute("""INSERT INTO website_enquiry_api_keys
                (institute_id,label,key_hash,is_active,created_at,revoked_at) VALUES (?,?,?,?,?,?)""",
                (institute, label, intake.hash_key(keys[label]), active, '2026-12-30', revoked))
        conn.commit()
    return keys


@pytest.fixture
def app(database, monkeypatch):
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY=secrets.token_hex(32), APP_ENV='production',
                      TENANT_RESOLUTION_MODE='strict', RATELIMIT_ENABLED=True,
                      RATELIMIT_STORAGE_URI='memory://')
    csrf.init_app(app)
    limiter.init_app(app)
    app.register_blueprint(website_bp)
    tenant_context.init_tenant_context(app)
    monkeypatch.setattr(enquiry_api, 'get_conn', database)
    for institute_id in (7, 8, 9):
        monkeypatch.delenv(f'WEBSITE_ENQUIRY_ALERT_PHONES_INST_{institute_id}', raising=False)
    monkeypatch.setattr(enquiry_api, 'send_sms', lambda *a, **kw: pytest.fail('Unexpected SMS'))
    monkeypatch.setattr(tenant_context, 'get_conn', lambda: pytest.fail('Unexpected tenant lookup'))
    return app


@pytest.fixture
def payload():
    token = secrets.token_hex(8)
    return dict(enquiry_id=str(uuid4()), name=token, phone='6' + '0' * 9,
                email=f'{token}@example.invalid', course='Unlisted curriculum',
                message=secrets.token_hex(12), source='course_detail',
                submitted_at='2026-12-30T10:15:00+05:30')


def post(app, key, payload=None, **kwargs):
    headers = kwargs.pop('headers', {})
    if key is not None:
        headers['Authorization'] = 'Bearer ' + key
    if payload is not None:
        kwargs['json'] = payload
    return app.test_client().post(ENDPOINT, base_url=kwargs.pop('base_url', 'https://intake.invalid'),
                                  headers=headers, **kwargs)


def rows(database, sql, args=()):
    with closing(database()) as conn:
        return [dict(row) for row in conn.execute(sql, args).fetchall()]


def test_optional_sms_is_scoped_and_only_attempted_after_commit(app, database, keys, payload, monkeypatch, caplog):
    attempts = []
    recipient = '+12025550123'
    message = 'New website enquiry received in ERP. Open Leads to follow up.'

    def send_sms(phone, text, *, quiet):
        committed = rows(database, 'SELECT id FROM website_enquiries WHERE institute_id=7 AND enquiry_id=?',
                         (payload['enquiry_id'],))
        attempts.append((phone, text, quiet, bool(committed)))
        raise RuntimeError(f'Gateway debug details {recipient} {payload["name"]}')

    monkeypatch.setattr(enquiry_api, 'send_sms', send_sms)
    assert post(app, keys['other'], payload).status_code == 201
    assert attempts == []
    monkeypatch.setenv('WEBSITE_ENQUIRY_ALERT_PHONES_INST_7', recipient)
    assert post(app, keys['primary'], dict(payload, phone='invalid')).status_code == 400
    assert post(app, keys['other'], dict(payload, enquiry_id=str(uuid4()))).status_code == 201
    assert attempts == []
    with caplog.at_level(logging.WARNING):
        created = post(app, keys['primary'], payload)
        replay = post(app, keys['primary'], payload)
    assert (created.status_code, created.json) == (201, {'status': 'created'})
    assert (replay.status_code, replay.json) == (200, {'status': 'already_received'})
    assert attempts == [(recipient, message, True, True)]
    assert caplog.messages.count('Website enquiry SMS alert failed.') == 1
    for private_value in (recipient, payload['name'], payload['email'], payload['phone'], payload['message']):
        assert private_value not in caplog.text
        assert private_value not in message


def test_creates_lead_and_isolates_idempotency_by_key(app, keys, database, payload):
    response = post(app, keys['primary'], payload | {'institute_id': 8, 'enquiry_id': payload['enquiry_id'].upper()},
                    query_string={'institute_id': 8}, headers={'X-Institute-Id': '8'})
    assert (response.status_code, response.json) == (201, {'status': 'created'})
    replay = post(app, keys['primary'], payload)
    assert (replay.status_code, replay.json) == (200, {'status': 'already_received'})
    assert len(rows(database, 'SELECT id FROM leads')) == 1
    other = post(app, keys['other'], payload)
    assert (other.status_code, other.json) == (201, {'status': 'created'})

    leads = rows(database, 'SELECT * FROM leads ORDER BY institute_id')
    assert [(row['institute_id'], row['assigned_to_id']) for row in leads] == [(7, 14), (8, 13)]
    for row in leads:
        assert row['lead_source'] == 'Website'
        assert row['stage'] == 'New Lead'
        assert row['next_followup_date'] == datetime.now(intake.IST).date().isoformat()
        assert row['email'] == payload['email']
        assert row['interested_courses'] == payload['course']
        assert payload['message'] in row['notes']
        assert payload['source'] in row['notes'] and payload['submitted_at'] in row['notes']
        assert 'Repeat phone number' not in row['notes']
    mappings = rows(database, 'SELECT institute_id,enquiry_id,lead_id,source,submitted_at FROM website_enquiries ORDER BY institute_id')
    assert all(row['enquiry_id'] == payload['enquiry_id'] for row in mappings)
    assert [row['lead_id'] for row in mappings] == [row['id'] for row in leads]
    assert all(row['source'] == payload['source'] and row['submitted_at'] == payload['submitted_at'] for row in mappings)


def test_repeat_phone_is_visible_only_to_staff(app, keys, database, payload):
    assert post(app, keys['primary'], payload).status_code == 201
    with closing(database()) as conn:
        conn.execute("UPDATE leads SET phone=? WHERE institute_id=7", ('+91 ' + payload['phone'],))
        conn.commit()
    before = rows(database, 'SELECT * FROM leads')
    repeat = post(app, keys['primary'], payload | {'enquiry_id': str(uuid4())})
    assert (repeat.status_code, repeat.json) == (201, {'status': 'created'})
    after = rows(database, 'SELECT * FROM leads ORDER BY id')
    assert len(after) == 2 and after[:1] == before
    assert 'Repeat phone number' in after[1]['notes']


def test_missing_invalid_inactive_and_revoked_keys_share_401(app, keys, database, payload):
    for key in (None, '', 'malformed', secrets.token_urlsafe(32), keys['inactive'], keys['revoked']):
        response = post(app, key, payload)
        assert (response.status_code, response.json) == (401, {'error': 'unauthorized'})
    assert rows(database, 'SELECT id FROM leads') == []


def test_ownerless_key_fails_without_writes(app, keys, database, payload):
    response = post(app, keys['ownerless'], payload)
    assert (response.status_code, response.json) == (503, {'error': 'unavailable'})
    assert rows(database, 'SELECT id FROM leads') == []
    assert rows(database, 'SELECT id FROM website_enquiries') == []


def test_invalid_input_and_payload_limits(app, keys, database, payload):
    for field, invalid in (
        ('phone', '+91' + payload['phone']), ('phone', int(payload['phone'])),
        ('submitted_at', '2026-12-30T10:15:00'), ('submitted_at', '2026-12-30T10:15:00+00:99'),
        ('enquiry_id', 'wrong'), ('name', 'x' * 121), ('message', None),
        ('email', 'invalid'), ('course', []), ('unexpected', 'unrecognized'),
    ):
        response = post(app, keys['primary'], payload | {field: invalid})
        assert response.status_code == 400
        assert ('body' if field == 'unexpected' else field) in response.json['fields']
    for field in ('enquiry_id', 'name', 'phone', 'source', 'submitted_at', 'course'):
        assert post(app, keys['primary'], {k: v for k, v in payload.items() if k != field}).status_code == 400
    for body in (b'[]', b'{"name": NaN}', b'{"name": "a", "name": "b"}', b'\xFF'):
        assert post(app, keys['primary'], data=body, content_type='application/json').status_code == 400
    assert post(app, keys['primary'], data=b'x', content_type='text/plain').status_code == 415
    oversized = b'x' * (enquiry_api.MAX_BODY_BYTES + 1)
    assert post(app, keys['primary'], data=oversized, content_type='application/json').status_code == 413
    assert post(app, keys['primary'], content_type='application/json', environ_overrides={
        'wsgi.input': io.BytesIO(oversized), 'wsgi.input_terminated': True, 'CONTENT_LENGTH': '',
    }).status_code == 413
    assert rows(database, 'SELECT id FROM leads') == []


def test_optional_email_variants_are_accepted(app, keys, database, payload):
    base = {k: v for k, v in payload.items() if k not in ('email', 'message')}
    for fields in ({}, {'email': None}, {'email': ''}):
        assert post(app, keys['primary'], base | fields | {'enquiry_id': str(uuid4())}).status_code == 201
    assert rows(database, 'SELECT email FROM leads') == [{'email': None}] * 3


def test_concurrent_retries_create_one_lead(app, keys, database, payload):
    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(post, app, keys['primary'], payload)
        second = workers.submit(post, app, keys['primary'], payload)
        assert sorted((first.result().status_code, second.result().status_code)) == [200, 201]
    assert len(rows(database, 'SELECT id FROM leads')) == 1
    assert len(rows(database, 'SELECT id FROM website_enquiries')) == 1


def test_unique_constraint_race_rolls_back_second_lead(app, keys, database, payload, monkeypatch):
    assert post(app, keys['primary'], payload).status_code == 201
    real_received = intake.received
    checks = iter((False, True))
    monkeypatch.setattr(intake, 'received', lambda *args: next(checks) and real_received(*args))
    replay = post(app, keys['primary'], payload)
    assert (replay.status_code, replay.json) == (200, {'status': 'already_received'})
    assert len(rows(database, 'SELECT id FROM leads')) == 1


def test_rate_limit_response_and_log_safety(app, keys, payload, caplog, monkeypatch, database):
    caplog.set_level(logging.INFO)
    client_address = '192.0.2.1'
    private_values = [payload[field] for field in ('name', 'phone', 'email', 'message')] + [keys['primary']]

    def fail_commit(*_args):
        raise sqlite3.OperationalError(' '.join(private_values))

    monkeypatch.setattr(intake, 'receive', fail_commit)
    for _ in range(30):
        assert post(app, keys['primary'], payload, environ_overrides={'REMOTE_ADDR': client_address}).status_code == 503
    limited = post(app, keys['primary'], payload, environ_overrides={'REMOTE_ADDR': client_address},
                   headers={'X-Forwarded-For': '192.0.2.2'})
    assert (limited.status_code, limited.json) == (429, {'error': 'rate_limited'})
    assert 'Website enquiry intake operation failed.' in caplog.text
    assert all(value not in caplog.text for value in private_values + [client_address])
    assert rows(database, 'SELECT id FROM leads') == []


def test_https_and_csrf_boundaries(app, keys, payload):
    assert post(app, keys['primary'], payload, base_url='http://intake.invalid').status_code == 400
    assert post(app, keys['primary'], payload).status_code == 201
    app.config['TENANT_RESOLUTION_MODE'] = 'off'
    client = app.test_client()
    assert client.get(ENDPOINT, base_url='https://intake.invalid').status_code == 405
    assert client.post('/enquire', base_url='https://intake.invalid', data=payload).status_code == 400
    assert client.post('/enquire', base_url='https://intake.invalid', headers={
        'Authorization': 'Bearer ' + keys['primary'],
    }).status_code == 400


def test_key_helper_rotates_only_local_institute_key(tmp_path, capsys, monkeypatch):
    database = tmp_path / 'local.db'
    path = tmp_path / 'handoff.json'
    monkeypatch.setattr(website_enquiry_keys, 'private_destination', lambda path: path)

    def write_test_handoff(destination, handoff):
        with destination.open('x', encoding='utf-8') as handle:
            json.dump(handoff, handle)

    monkeypatch.setattr(website_enquiry_keys, 'write_handoff', write_test_handoff)
    with closing(sqlite3.connect(database)) as conn:
        conn.execute('CREATE TABLE institutes (id INTEGER PRIMARY KEY)')
        conn.execute('INSERT INTO institutes VALUES (7),(8)')
        intake.init_sqlite_schema(conn)
        conn.execute("""INSERT INTO website_enquiry_api_keys (id,institute_id,label,key_hash,created_at)
            VALUES (1,7,'initial',?,'2026-12-30'),(2,8,'other',?,'2026-12-30')""",
            tuple(intake.hash_key(secrets.token_urlsafe(32)) for _ in range(2)))
        conn.commit()
    args = ['--label', 'rotation', '--rotate-key-id', '1', '--out', str(path), '--sqlite', str(database)]
    with pytest.raises(SystemExit) as error:
        website_enquiry_keys.main(args + ['--institute-id', '8'])
    assert error.value.code == 2 and not path.exists()
    website_enquiry_keys.main(args + ['--institute-id', '7'])
    handoff = json.loads(path.read_text(encoding='utf-8'))
    assert intake.KEY_FORMAT.fullmatch(handoff['key'])
    assert handoff['key'] not in capsys.readouterr().out
    with closing(sqlite3.connect(database)) as conn:
        keys = conn.execute('SELECT institute_id,is_active,key_hash FROM website_enquiry_api_keys ORDER BY id').fetchall()
    assert [(institute, active) for institute, active, _ in keys] == [(7, 0), (8, 1), (7, 1)]
    assert keys[-1][2] == intake.hash_key(handoff['key'])
