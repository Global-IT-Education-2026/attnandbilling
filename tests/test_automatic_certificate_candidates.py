"""Regression for program 20 / invoiced course 39, including both consumers."""
from datetime import datetime, timedelta, timezone
import sqlite3
import uuid

from flask import Flask
from jinja2 import DictLoader
import pytest

from db import MySQLConnectionWrapper
from modules.certificates.automatic import find_certificate_candidates
from mysql_fixture import mysql_server


NOW = datetime.now(timezone.utc).replace(microsecond=0)
OLD = (NOW - timedelta(hours=25)).strftime('%Y-%m-%d %H:%M:%S')
SCHEMA = '''
CREATE TABLE students (id INTEGER PRIMARY KEY,institute_id INTEGER,full_name TEXT);
CREATE TABLE courses (id INTEGER PRIMARY KEY,institute_id INTEGER,course_name TEXT);
CREATE TABLE invoices (id INTEGER PRIMARY KEY,institute_id INTEGER,student_id INTEGER,status TEXT);
CREATE TABLE invoice_items (id INTEGER PRIMARY KEY,invoice_id INTEGER,course_id INTEGER);
CREATE TABLE lms_programs (id INTEGER PRIMARY KEY,institute_id INTEGER,course_id INTEGER);
CREATE TABLE lms_course_program_map (id INTEGER PRIMARY KEY,course_id INTEGER,program_id INTEGER);
CREATE TABLE lms_final_exam_attempts (id INTEGER PRIMARY KEY,institute_id INTEGER,student_id INTEGER,course_id INTEGER,score_percent REAL,submitted_at TEXT);
CREATE TABLE certificates (id INTEGER PRIMARY KEY,institute_id INTEGER,student_id INTEGER,course_id INTEGER,template_id INTEGER,status TEXT,issue_date TEXT);
CREATE TABLE certificate_templates (id INTEGER PRIMARY KEY,background_filename TEXT);
CREATE TABLE certificate_settings (id INTEGER PRIMARY KEY,auto_generate_certificates INTEGER,default_pass_percentage REAL);
INSERT INTO students VALUES (579,1,'Test Student'),(580,2,'Foreign Student'),(581,1,'Another Student');
INSERT INTO courses VALUES (39,1,'Office Management'),(20,1,'Unrelated Course'),(40,2,'Foreign Course'),(55,1,'Mapped Course');
INSERT INTO invoices VALUES (1,1,579,'paid'),(2,2,580,'paid'),(3,1,581,'paid');
INSERT INTO invoice_items VALUES (1,1,39),(2,1,20),(3,2,40),(4,3,39);
INSERT INTO lms_programs VALUES (20,1,39),(21,2,40),(22,1,55);
INSERT INTO certificate_settings VALUES (1,1,50);
INSERT INTO certificate_templates VALUES (1,'background.png');
'''


@pytest.fixture(params=['sqlite', 'mysql'])
def database(request, tmp_path):
    connections = []
    if request.param == 'mysql':
        import pymysql
        options = dict(request.getfixturevalue('mysql_server'))
        name = 'test_certificate_candidates_' + uuid.uuid4().hex[:12]
        admin = pymysql.connect(**options)
        with admin.cursor() as cur:
            cur.execute('CREATE DATABASE ' + name)
        options['database'] = name
        raw = pymysql.connect(**options)
        try:
            with raw.cursor() as cur:
                for statement in SCHEMA.split(';'):
                    if statement.strip():
                        cur.execute(statement.replace('INTEGER PRIMARY KEY', 'INTEGER PRIMARY KEY AUTO_INCREMENT'))
            raw.commit()
        finally:
            raw.close()

        def connect():
            conn = MySQLConnectionWrapper(pymysql.connect(**options))
            connections.append(conn)
            return conn
    else:
        path = tmp_path / 'certificates.db'

        def connect():
            conn = sqlite3.connect(path)
            conn.row_factory = sqlite3.Row
            connections.append(conn)
            return conn

        conn = connect()
        conn.executescript(SCHEMA)
        conn.close()
    conn = connect()
    conn.execute('INSERT INTO lms_final_exam_attempts VALUES (126,1,579,20,98,?)', (OLD,))
    conn.execute('INSERT INTO lms_final_exam_attempts VALUES (127,2,580,21,98,?)', (OLD,))
    conn.execute('INSERT INTO lms_final_exam_attempts VALUES (128,1,581,20,98,?)', (OLD,))
    conn.commit()
    conn.close()
    try:
        yield connect
    finally:
        for conn in connections:
            if hasattr(conn, '_conn'):
                if conn._conn.open:
                    conn.close()
            else:
                conn.close()
        if request.param == 'mysql':
            with admin.cursor() as cur:
                cur.execute('DROP DATABASE ' + name)
            admin.close()


def execute(database, sql, args=()):
    conn = database()
    try:
        result = list(conn.execute(sql, args).fetchall())
        conn.commit()
        return result
    finally:
        conn.close()


def candidates(database, tenant=1, student=579, now=NOW):
    conn = database()
    try:
        return [dict(row) for row in find_certificate_candidates(conn.cursor(), tenant, 50, student_id=student, now=now)]
    finally:
        conn.close()


def test_program_id_resolves_to_invoiced_course_not_equal_numbered_course(database):
    assert [(row['student_id'], row['course_id']) for row in candidates(database)] == [(579,39)]


def test_cohort_and_student_filters_are_scoped_to_institute(database):
    assert [(row['student_id'],row['course_id']) for row in candidates(database, student=None)] == [(579,39),(581,39)]
    assert [(row['student_id'],row['course_id']) for row in candidates(database, tenant=2, student=580)] == [(580,40)]
    assert candidates(database, tenant=2) == []


def test_explicit_mapping_is_supported_and_takes_precedence(database):
    execute(database,'INSERT INTO invoice_items VALUES (5,1,55)')
    execute(database,'INSERT INTO lms_course_program_map VALUES (1,55,20)')
    assert [row['course_id'] for row in candidates(database)] == [39,55]
    # When a course has an explicit syllabus map, its obsolete direct link is insufficient.
    execute(database,'INSERT INTO lms_course_program_map VALUES (2,39,22)')
    assert [row['course_id'] for row in candidates(database)] == [55]


@pytest.mark.parametrize('age,expected', [(86399,False),(86400,True),(86401,True)])
def test_waits_exactly_24_hours_in_utc(database, age, expected):
    submitted = (NOW-timedelta(seconds=age)).strftime('%Y-%m-%d %H:%M:%S')
    execute(database,'UPDATE lms_final_exam_attempts SET submitted_at=? WHERE id=126',(submitted,))
    assert bool(candidates(database)) is expected


@pytest.mark.parametrize('sql', [
    'UPDATE lms_final_exam_attempts SET score_percent=49 WHERE id=126',
    'UPDATE invoices SET status=\'cancelled\' WHERE id=1',
    'DELETE FROM invoice_items WHERE invoice_id=1',
    'UPDATE lms_final_exam_attempts SET institute_id=2 WHERE id=126',
    'UPDATE lms_programs SET institute_id=2 WHERE id=20',
    'UPDATE courses SET institute_id=2 WHERE id=39',
    'UPDATE students SET institute_id=2 WHERE id=579',
])
def test_excludes_failed_uninvoiced_cancelled_and_cross_institute_data(database,sql):
    execute(database,sql)
    assert candidates(database) == []


def test_existing_certificate_is_excluded_without_hiding_other_students(database):
    execute(database,"INSERT INTO certificates VALUES (1,1,579,39,1,'Active','2026-01-01')")
    assert candidates(database) == []
    assert [row['student_id'] for row in candidates(database,student=None)] == [581]


@pytest.fixture
def portal(database,monkeypatch):
    from modules.certificates import routes
    conn=database()
    raw=getattr(conn,'_conn',conn)
    raw.cursor().execute('CREATE TABLE branches(id INTEGER PRIMARY KEY,institute_id INTEGER)')
    raw.cursor().execute('ALTER TABLE students ADD COLUMN branch_id INTEGER DEFAULT 1')
    conn.execute('INSERT INTO branches VALUES(1,1),(3,2)')
    conn.commit();conn.close()
    app = Flask(__name__)
    app.config.update(TESTING=True,SECRET_KEY='certificate-candidate-test')
    app.register_blueprint(routes.certificates_bp)
    app.add_url_rule('/student/login',endpoint='students.login',view_func=lambda:'login')
    app.jinja_loader = DictLoader({'certificates/my_certificates.html':'{% for cert in certs %}course={{ cert.course_id }};{% endfor %}'})
    monkeypatch.setattr(routes,'get_conn',database)
    monkeypatch.setattr(routes,'get_company_profile',lambda:{})
    monkeypatch.setattr(routes,'get_current_institute_id',lambda default=None:1)
    client = app.test_client()
    with client.session_transaction() as state:
        state.update(student_id=579,institute_id=1)
    return client,routes


def fake_issue(conn, student_id, course_id, **kwargs):
    assert student_id == 579 and course_id == 39
    assert not kwargs.get('force')
    conn.execute("INSERT INTO certificates (institute_id,student_id,course_id,template_id,status,issue_date) VALUES (1,?,?,1,'Active','2026-01-01')",(student_id,course_id))
    return 'TEST-CERT'


def test_student_page_issues_real_course_and_second_visit_is_idempotent(database,portal,monkeypatch):
    client,routes = portal
    monkeypatch.setattr(routes.CertificateService,'issue_certificate',staticmethod(fake_issue))
    assert client.get('/student/certificates').data == b'course=39;'
    assert client.get('/student/certificates').data == b'course=39;'
    assert len(execute(database,'SELECT id FROM certificates')) == 1


def test_disabled_automation_does_not_issue_from_portal(database,portal,monkeypatch):
    client,routes = portal
    execute(database,'UPDATE certificate_settings SET auto_generate_certificates=0')
    monkeypatch.setattr(routes.CertificateService,'issue_certificate',staticmethod(lambda *a,**k:pytest.fail('Issuance must stay disabled')))
    assert client.get('/student/certificates').status_code == 200
    assert execute(database,'SELECT id FROM certificates') == []


def test_full_eligibility_service_still_blocks_candidate(database,portal,monkeypatch):
    client,routes = portal
    monkeypatch.setattr(routes.EligibilityService,'check_eligibility',staticmethod(lambda *a:(False,{'no_dues':False},{})))
    assert client.get('/student/certificates').status_code == 200
    assert execute(database,'SELECT id FROM certificates') == []


def test_unexpected_issuance_errors_are_logged_and_rolled_back(database,portal,monkeypatch,caplog):
    client,routes = portal
    def fail(conn,*args,**kwargs):
        conn.execute("INSERT INTO certificates (institute_id,student_id,course_id,template_id,status) VALUES (1,579,39,1,'Active')")
        raise RuntimeError('Test storage failure')
    monkeypatch.setattr(routes.CertificateService,'issue_certificate',staticmethod(fail))
    assert client.get('/student/certificates').status_code == 200
    assert execute(database,'SELECT id FROM certificates') == []
    assert 'student_id=579 course_id=39' in caplog.text


def test_background_task_uses_same_program_mapping_and_full_issue_service(database,monkeypatch):
    from scripts import auto_generate_certificates as task
    monkeypatch.setattr(task,'get_conn',database)
    monkeypatch.setattr(task,'get_current_institute_id',lambda default=None:1)
    monkeypatch.setattr(task.EligibilityService,'check_eligibility',staticmethod(lambda *a:(True,{},dict(exam_score=98,completion_date='2026-01-01'))))
    calls=[]
    def issue(conn,student_id,course_id,**kwargs):
        assert kwargs.get('force') is False
        calls.append((student_id,course_id))
        return 'TEST-CERT'
    monkeypatch.setattr(task.CertificateService,'issue_certificate',staticmethod(issue))
    task.run()
    assert calls == [(579,39),(581,39)]

def test_staff_graded_branch_does_not_run_student_page_auto_issuance(database,portal,monkeypatch):
    client,routes=portal
    execute(database,'UPDATE students SET institute_id=2,branch_id=3 WHERE id=579')
    monkeypatch.setattr(routes,'get_current_institute_id',lambda default=None:2)
    monkeypatch.setattr(routes,'find_certificate_candidates',lambda *a,**kw:pytest.fail('Staff reviewed branch cannot enter auto issuance'))
    with client.session_transaction() as session:session['institute_id']=2
    assert client.get('/student/certificates').status_code==200
