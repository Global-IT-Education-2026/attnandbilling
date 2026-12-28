"""Production feature workflows on disposable SQLite and MySQL databases."""
from datetime import date, timedelta
from io import BytesIO
import sqlite3
import uuid

from flask import Flask
from openpyxl import load_workbook
import pymysql
import pytest

from db import MySQLConnectionWrapper
from mysql_fixture import mysql_server
from services import batch_schedule, branch_exam_grading as grading, ccba_marks_workbook as workbook, final_exam_schedule as schedule
from services import billing_scope
from modules.meta_leads import routes as meta
from modules.exams import routes as exams


SCHEMA = """
CREATE TABLE users(id INTEGER PRIMARY KEY,institute_id INTEGER,role VARCHAR(30),is_active INTEGER,branch_id INTEGER,can_view_all_branches INTEGER,full_name VARCHAR(100),username VARCHAR(100));
CREATE TABLE institute_memberships(user_id INTEGER,institute_id INTEGER,membership_role VARCHAR(40),is_active INTEGER);
CREATE TABLE branches(id INTEGER PRIMARY KEY,institute_id INTEGER,branch_name VARCHAR(100),is_active INTEGER);
CREATE TABLE courses(id INTEGER PRIMARY KEY,institute_id INTEGER,course_name VARCHAR(100),duration_hours INTEGER,is_active INTEGER);
CREATE TABLE batches(id INTEGER PRIMARY KEY,course_id INTEGER,branch_id INTEGER,batch_name VARCHAR(100),status VARCHAR(30),start_date VARCHAR(20),end_date VARCHAR(20),start_time VARCHAR(20),end_time VARCHAR(20));
CREATE TABLE students(id INTEGER PRIMARY KEY,institute_id INTEGER,branch_id INTEGER,student_code VARCHAR(50),full_name VARCHAR(100),phone VARCHAR(30),date_of_birth VARCHAR(20),status VARCHAR(20));
CREATE TABLE invoices(id INTEGER PRIMARY KEY,institute_id INTEGER,student_id INTEGER);
CREATE TABLE invoice_items(id INTEGER PRIMARY KEY,invoice_id INTEGER,course_id INTEGER);
CREATE TABLE lms_programs(id INTEGER PRIMARY KEY,institute_id INTEGER,course_id INTEGER,program_name VARCHAR(100),is_active INTEGER,is_deleted INTEGER);
CREATE TABLE lms_student_program_access(student_id INTEGER,program_id INTEGER,institute_id INTEGER,is_active INTEGER,access_status VARCHAR(20),access_end_date VARCHAR(20));
CREATE TABLE lms_batch_program_access(batch_id INTEGER,program_id INTEGER,institute_id INTEGER,is_active INTEGER,access_end_date VARCHAR(20));
CREATE TABLE student_batches(student_id INTEGER,batch_id INTEGER,status VARCHAR(20));
CREATE TABLE lms_course_program_map(course_id INTEGER,program_id INTEGER);
CREATE TABLE lms_program_chapters(program_id INTEGER,master_chapter_id INTEGER,is_visible INTEGER);
CREATE TABLE lms_master_chapters(id INTEGER PRIMARY KEY,status VARCHAR(20));
CREATE TABLE lms_question_bank(id INTEGER PRIMARY KEY,chapter_id INTEGER,institute_id INTEGER,is_shared INTEGER);
CREATE TABLE lms_final_exam_applications(id INTEGER PRIMARY KEY AUTOINCREMENT,institute_id INTEGER,student_id INTEGER,course_id INTEGER,verified_name VARCHAR(100),verified_phone VARCHAR(40),verified_dob VARCHAR(30),requested_exam_date VARCHAR(20),status VARCHAR(20),applied_on VARCHAR(40));
CREATE TABLE lms_final_exam_attempts(id INTEGER PRIMARY KEY,institute_id INTEGER DEFAULT 2,application_id INTEGER,student_id INTEGER,course_id INTEGER,correct_count INTEGER,total_questions INTEGER,submitted_at VARCHAR(40));
CREATE TABLE lms_final_exam_staff_marks(institute_id INTEGER,attempt_id INTEGER,assignment_marks DECIMAL(4,2),attendance_marks DECIMAL(4,2),updated_by INTEGER,updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,PRIMARY KEY(institute_id,attempt_id));
CREATE TABLE activity_logs(id INTEGER PRIMARY KEY AUTOINCREMENT,institute_id INTEGER,user_id INTEGER,branch_id INTEGER,action_type VARCHAR(40),module_name VARCHAR(60),record_id INTEGER,description TEXT,created_at VARCHAR(40));
INSERT INTO users VALUES(10,2,'admin',1,3,1,'Admin','admin'),(11,2,'staff',1,3,0,'Staff','staff'),(80,8,'admin',1,8,1,'Foreign','foreign');
INSERT INTO institute_memberships VALUES(10,2,'institute_admin',1),(11,2,'staff',1),(80,8,'institute_admin',1);
INSERT INTO branches VALUES(3,2,'Branch',1),(8,8,'Foreign',1),(9,2,'Inactive',0);
INSERT INTO courses VALUES(1,2,'CCBA',60,1),(8,8,'Foreign',60,1);
INSERT INTO batches VALUES(1,1,3,'Batch','active','2026-01-01','2027-01-01','09:00','10:00');
INSERT INTO students VALUES(1,2,3,'S1','Student','9999999999','2000-01-01','active'),(8,8,8,'F8','Foreign','9999999998','2000-01-01','active');
INSERT INTO lms_programs VALUES(26,2,1,'CCBA',1,0),(80,8,8,'Foreign',1,0);
INSERT INTO lms_student_program_access VALUES(1,26,2,1,'active',NULL),(8,80,8,1,'active',NULL);
INSERT INTO lms_program_chapters VALUES(26,1,1),(80,8,1);
INSERT INTO lms_master_chapters VALUES(1,'active'),(8,'active');
INSERT INTO lms_question_bank VALUES(1,1,2,0),(8,8,8,0);
"""


@pytest.fixture(params=['sqlite','mysql'])
def feature_db(request,tmp_path):
    if request.param=='sqlite':
        path=tmp_path/'features.db'
        def connect():
            c=sqlite3.connect(path);c.row_factory=sqlite3.Row;return c
        c=connect();c.executescript(SCHEMA);c.commit();c.close()
        yield connect
    else:
        options=dict(request.getfixturevalue('mysql_server'));name='features_'+uuid.uuid4().hex[:12]
        raw=pymysql.connect(**options)
        with raw.cursor() as cur:cur.execute('CREATE DATABASE '+name)
        raw.close();options['database']=name
        def connect():return MySQLConnectionWrapper(pymysql.connect(**options))
        c=connect()
        with c._conn.cursor() as cur:
            for statement in SCHEMA.replace('INTEGER PRIMARY KEY AUTOINCREMENT','INTEGER PRIMARY KEY AUTO_INCREMENT').split(';'):
                if statement.strip():cur.execute(statement)
        c.commit();c.close()
        try:yield connect
        finally:
            options.pop('database');raw=pymysql.connect(**options)
            with raw.cursor() as cur:cur.execute('DROP DATABASE '+name)
            raw.close()


@pytest.fixture
def feature_web(feature_db,monkeypatch):
    app=Flask('feature-tests');app.config.update(TESTING=True,SECRET_KEY='local-test')
    app.register_blueprint(meta.meta_leads_bp);app.register_blueprint(exams.exams_bp)
    app.add_url_rule('/login',endpoint='core.login',view_func=lambda:'login')
    app.add_url_rule('/dashboard',endpoint='core.dashboard',view_func=lambda:'dashboard')
    for module in [meta,exams]:
        monkeypatch.setattr(module,'get_conn',feature_db)
        monkeypatch.setattr(module,'get_current_institute_id',lambda **kw:2)
        monkeypatch.setattr(module,'render_template',lambda *a,**kw:'rendered')
    monkeypatch.setattr(billing_scope,'get_current_tenant',lambda:None)
    monkeypatch.setattr(meta,'log_activity',lambda *a,**kw:None)
    monkeypatch.setattr(meta,'list_routes',lambda inst:([],[]))
    client=app.test_client()
    with client.session_transaction() as s:s.update(user_id=10,role='admin',institute_id=2)
    return client


def test_schedule_preview_confirm_and_repeat_preserve_ownership_and_audit(feature_db,monkeypatch):
    c=feature_db();events=[]
    monkeypatch.setattr(schedule,'log_activity',lambda **kw:events.append(kw))
    preview=schedule.preview_manual_schedule(c.cursor(),2,3)
    assert preview['create_count']==1 and preview['student_count']==1
    assert c.execute('SELECT COUNT(*) n FROM lms_final_exam_applications').fetchone()['n']==0
    day=(date.today()+timedelta(days=2)).isoformat()
    _,ids=schedule.apply_manual_schedule(c,2,3,day,10)
    assert len(ids)==1 and events[0]['institute_id']==2 and events[0]['conn'] is c
    assert events[0]['action_type']=='manual_schedule'
    row=c.execute('SELECT institute_id,student_id,status FROM lms_final_exam_applications').fetchone()
    assert row['institute_id']==2 and row['student_id']==1 and row['status']=='APPROVED'
    _,again=schedule.apply_manual_schedule(c,2,3,day,10)
    assert again==ids
    c.close()


@pytest.mark.parametrize('branch',[8,9,None])
def test_unowned_or_inactive_schedule_branch_never_writes(feature_db,branch):
    c=feature_db()
    with pytest.raises(ValueError):schedule.apply_manual_schedule(c,2,branch,date.today().isoformat(),10)
    assert c.execute('SELECT COUNT(*) n FROM lms_final_exam_applications').fetchone()['n']==0
    c.close()


def seed_attempt(c):
    c.execute("INSERT INTO lms_final_exam_applications(id,institute_id,student_id,course_id,status,requested_exam_date,applied_on) VALUES(1,2,1,26,'APPROVED','2026-12-28','2026-12-28')")
    c.execute("INSERT INTO lms_final_exam_attempts(id,application_id,student_id,course_id,correct_count,total_questions,submitted_at) VALUES(1,1,1,26,4,10,'2026-12-28')")


def test_staff_marks_upsert_and_review_ignore_foreign_grading(feature_db):
    c=feature_db();seed_attempt(c)
    assert grading.requires_staff_grading(c.cursor(),1)
    assert not grading.requires_staff_grading(c.cursor(),8)
    grading.save_marks(c.cursor(),8,1,80,40,10)
    assert grading.reviewed_program_marks(c.cursor(),1,26,2)['assignment_marks'] is None
    grading.save_marks(c.cursor(),2,1,10,30,8);grading.save_marks(c.cursor(),2,1,10,35,9)
    own=grading.reviewed_program_marks(c.cursor(),1,26,2)
    assert float(own['assignment_marks'])==35 and float(own['attendance_marks'])==9
    assert grading.mcq_mark(own)==20
    assert grading.reviewed_program_marks(c.cursor(),1,26,8) is None
    c.close()


def test_fee_exception_requires_approved_application_and_matching_tenant(feature_db):
    c=feature_db();seed_attempt(c)
    assert not schedule.has_manual_fee_override(c.cursor(),2,1,1)
    c.execute("INSERT INTO activity_logs(institute_id,action_type,module_name,record_id) VALUES(8,'manual_schedule','lms_final_exam_applications',1)")
    assert not schedule.has_manual_fee_override(c.cursor(),2,1,1)
    c.execute("INSERT INTO activity_logs(institute_id,action_type,module_name,record_id) VALUES(2,'manual_schedule','lms_final_exam_applications',1)")
    assert schedule.has_manual_fee_override(c.cursor(),2,1,1)
    assert not schedule.has_manual_fee_override(c.cursor(),8,1,1)
    assert not schedule.has_manual_fee_override(c.cursor(),2,1,999)
    c.close()


@pytest.mark.parametrize('path',['/admin/meta-leads/mappings','/lms_admin/final-exam/manual-schedule','/lms_admin/final-exam/ccba-marks'])
def test_staff_endpoints_recheck_revoked_membership(feature_web,feature_db,path):
    c=feature_db();c.execute('UPDATE institute_memberships SET is_active=0 WHERE user_id=10');c.commit();c.close()
    assert feature_web.get(path).status_code==403


@pytest.mark.parametrize('field,value',[('course_id',8),('branch_id',8),('counsellor_user_id',80),('page_id','invalid')])
def test_invalid_meta_mapping_never_calls_store(feature_web,monkeypatch,field,value):
    monkeypatch.setattr(meta,'save_route',lambda **kw:pytest.fail('Unowned mapping must not be saved'))
    data=dict(page_id='123',form_id='456',course_id=1,batch_id=1,branch_id=3,counsellor_user_id=11,is_active='1');data[field]=value
    assert feature_web.post('/admin/meta-leads/mappings',data=data).status_code==200


def test_valid_meta_mapping_uses_exact_institute_and_actor(feature_web,monkeypatch):
    calls=[];monkeypatch.setattr(meta,'save_route',lambda **kw:calls.append(kw) or 5)
    response=feature_web.post('/admin/meta-leads/mappings',data=dict(page_id='123',form_id='456',course_id=1,batch_id=1,branch_id=3,counsellor_user_id=11,is_active='1'))
    assert response.status_code==302
    assert calls[0]['institute_id']==2 and calls[0]['actor_user_id']==10


def test_unavailable_meta_credentials_cannot_report_success(feature_web,monkeypatch):
    def fail(*args):raise RuntimeError('not configured')
    monkeypatch.setattr(meta,'list_routes',fail)
    assert feature_web.get('/admin/meta-leads/mappings').status_code==503


@pytest.mark.parametrize('raw',['NaN','Infinity','-1','40.01','1.001',''])
def test_mark_boundaries(raw):
    with pytest.raises(ValueError):grading.parse_mark(raw,40)


def test_workbook_rejects_changed_identity_or_score_and_keeps_text_safe():
    attempts=[dict(id=1,student_code='=NOT_A_FORMULA',full_name='+Not a formula',correct_count=7,total_questions=10,assignment_marks=None,attendance_marks=None)]
    book=load_workbook(workbook.export_marks(attempts));sheet=book.active
    assert sheet['B2'].data_type=='s' and sheet['C2'].data_type=='s'
    sheet['E2']=35;sheet['F2']=9
    payload=BytesIO();book.save(payload);payload.seek(0)
    assert workbook.load_marks(payload,attempts)==[(1,35,9)]
    sheet['A2']=999;payload=BytesIO();book.save(payload);payload.seek(0)
    with pytest.raises(ValueError,match='unknown or outdated'):workbook.load_marks(payload,attempts)


@pytest.mark.parametrize('start,today,days,label',[
    ('2026-12-21','2026-12-28',6,'6 academy days completed'),
    ('2026-12-28','2026-12-28',1,'Starts today'),
    ('2026-12-29','2026-12-28',0,'Starts in 1 academy day'),
])
def test_academy_calendar_inclusive_dates_and_holiday_exclusion(start,today,days,label):
    value=batch_schedule.batch_start_summary(start,today=date.fromisoformat(today),holidays={'2026-12-25'})
    assert value['academy_days_elapsed']==days and value['status_label']==label


def test_academy_custom_week_invalid_and_nonworking_start():
    assert batch_schedule.batch_start_summary('bad')['academy_days_elapsed'] is None
    value=batch_schedule.batch_start_summary('2026-12-28',working_days=[0,2],today=date(2026,12,30))
    assert value['academy_days_elapsed']==2
    assert batch_schedule.batch_start_summary('2026-12-29',working_days=[0],today=date(2026,12,28))['status_label']=='Starts on next academy day'

def test_automatic_certificate_issue_cannot_bypass_staff_review_even_with_force(feature_db):
    from modules.certificates.services import CertificateService
    c=feature_db()
    with pytest.raises(ValueError,match='staff-reviewed'):
        CertificateService.issue_certificate(c,1,1,force=True)
    c.close()


def test_reviewed_marks_do_not_resolve_foreign_student_on_owned_program(feature_db):
    c=feature_db()
    c.execute("INSERT INTO lms_final_exam_applications(id,student_id,course_id,status) VALUES(88,8,26,'APPROVED')")
    c.execute("INSERT INTO lms_final_exam_attempts(id,institute_id,application_id,student_id,course_id,correct_count,total_questions,submitted_at) VALUES(88,8,88,8,26,10,10,'2026-12-28')")
    assert grading.reviewed_program_marks(c.cursor(),8,26,2) is None
    c.close()


def test_mysql_meta_store_upsert_and_review_filter_keep_tenants_separate(feature_db,monkeypatch):
    from services import meta_lead_routes
    c=feature_db()
    if not hasattr(c,'_conn'):
        c.close();pytest.skip('Routing store is a MySQL integration.')
    with c._conn.cursor() as cur:
        cur.execute("""CREATE TABLE routes(id INTEGER PRIMARY KEY AUTO_INCREMENT,institute_id INTEGER,page_id VARCHAR(40),form_id VARCHAR(40),course_id INTEGER,batch_id INTEGER,branch_id INTEGER,counsellor_user_id INTEGER,is_active INTEGER,created_by_user_id INTEGER,updated_by_user_id INTEGER,created_at DATETIME(6),updated_at DATETIME(6),UNIQUE(institute_id,page_id,form_id))""")
        cur.execute("""CREATE TABLE notifications(page_id VARCHAR(40),form_id VARCHAR(40),state VARCHAR(30),institute_id INTEGER)""")
        cur.execute("INSERT INTO notifications VALUES('123','456','REVIEW',NULL),('123','456','REVIEW',8)")
    c.commit();c.close()
    def external():
        raw=feature_db()._conn;raw.cursorclass=pymysql.cursors.DictCursor;return raw
    monkeypatch.setattr(meta_lead_routes,'connect',external)
    data=dict(page_id='123',form_id='456',course_id=1,batch_id=1,branch_id=3,counsellor_user_id=11,is_active=True,actor_user_id=10)
    first=meta_lead_routes.save_route(institute_id=2,**data)
    assert first==meta_lead_routes.save_route(institute_id=2,**data)
    routes,reviews=meta_lead_routes.list_routes(2)
    assert len(routes)==1 and int(reviews[0]['pending_review'])==1
    meta_lead_routes.save_route(institute_id=8,**data)
    routes,reviews=meta_lead_routes.list_routes(2)
    assert len(routes)==1 and not reviews  # Ambiguous unowned review is hidden.

@pytest.mark.parametrize('extra',[{'platform_account_id':9},{'support_session_id':'support'},{'institute_id':8},{'role':'viewer'}])
def test_meta_and_manual_schedule_deny_stale_or_support_sessions(feature_web,extra):
    with feature_web.session_transaction() as session:session.update(extra)
    for path in ['/admin/meta-leads/mappings','/lms_admin/final-exam/manual-schedule']:
        assert feature_web.get(path).status_code in (302,403)


@pytest.mark.parametrize('actor,role,expected',[(10,'admin','2026-12-01'),(11,'admin','2026-01-01')])
def test_only_database_admin_can_change_academy_start_date(feature_db,monkeypatch,actor,role,expected):
    from modules.attendance import routes as attendance
    c=feature_db()
    raw=getattr(c,'_conn',c)
    for ddl in ['ALTER TABLE branches ADD COLUMN opening_time VARCHAR(10)','ALTER TABLE branches ADD COLUMN closing_time VARCHAR(10)','ALTER TABLE batches ADD COLUMN trainer_id INTEGER','ALTER TABLE batches ADD COLUMN updated_at VARCHAR(40)']:
        raw.cursor().execute(ddl)
    c.execute('UPDATE courses SET is_active=0 WHERE id=1')
    c.commit();c.close()
    monkeypatch.setattr(attendance,'get_conn',feature_db)
    monkeypatch.setattr(attendance,'get_current_institute_id',lambda **kw:2)
    monkeypatch.setattr(attendance,'log_activity',lambda *a,**kw:None)
    app=Flask('academy-edit');app.config.update(TESTING=True,SECRET_KEY='test')
    app.register_blueprint(attendance.attendance_bp,url_prefix='/attendance')
    client=app.test_client()
    with client.session_transaction() as session:session.update(user_id=actor,role=role,institute_id=2)
    response=client.post('/attendance/batches/1/edit',data=dict(batch_name='Batch',course_id='1',start_date='2026-12-01',end_date='2027-01-01',start_time='09:00',end_time='10:00'))
    assert response.status_code==302
    c=feature_db()
    assert c.execute('SELECT start_date FROM batches WHERE id=1').fetchone()['start_date']==expected
    assert c.execute('SELECT course_id FROM batches WHERE id=1').fetchone()['course_id']==1
    c.close()

def add_exam_route_columns(c):
    raw=getattr(c,'_conn',c)
    for ddl in ['CREATE TABLE certificates(id INTEGER PRIMARY KEY,student_id INTEGER,course_id INTEGER,status VARCHAR(20))']:
        raw.cursor().execute(ddl)


def test_ccba_reapply_preserves_results_and_cannot_create_duplicate_pending_request(feature_web,feature_db,monkeypatch):
    c=feature_db();add_exam_route_columns(c);seed_attempt(c)
    before=dict(c.execute('SELECT * FROM lms_final_exam_attempts WHERE id=1').fetchone())
    feature_web.application.config['DB_TYPE']='mysql' if hasattr(c,'_conn') else 'sqlite'
    c.commit();c.close()
    monkeypatch.setattr(exams,'_student_required_redirect',lambda **kw:None)
    with feature_web.session_transaction() as session:session['student_id']=1
    day=(date.today()+timedelta(days=1)).isoformat()
    for _ in range(2):
        assert feature_web.post('/student/final-exam/reapply',data={'requested_exam_date':day}).status_code==302
    c=feature_db()
    assert c.execute("SELECT COUNT(*) n FROM lms_final_exam_applications WHERE status='PENDING'").fetchone()['n']==1
    assert dict(c.execute('SELECT * FROM lms_final_exam_attempts WHERE id=1').fetchone())==before
    assert c.execute("SELECT institute_id FROM lms_final_exam_applications WHERE status='PENDING'").fetchone()['institute_id']==2
    c.close()


def test_submitted_owned_staff_marks_route_writes_only_the_owned_attempt(feature_web,feature_db):
    c=feature_db();add_exam_route_columns(c);seed_attempt(c)
    c.execute("INSERT INTO lms_final_exam_applications(id,institute_id,student_id,course_id,status) VALUES(88,8,8,80,'APPROVED')")
    c.commit();c.close()
    response=feature_web.post('/lms_admin/final-exam/applications/1/marks',data={'assignment_marks':'35','attendance_marks':'9'})
    assert response.status_code==302
    c=feature_db()
    mark=c.execute('SELECT * FROM lms_final_exam_staff_marks WHERE attempt_id=1').fetchone()
    assert mark['institute_id']==2 and float(mark['assignment_marks'])==35
    c.close()
    assert feature_web.post('/lms_admin/final-exam/applications/88/marks',data={'assignment_marks':'40','attendance_marks':'10'}).status_code==302
    c=feature_db();assert c.execute('SELECT COUNT(*) n FROM lms_final_exam_staff_marks').fetchone()['n']==1;c.close()

def test_marks_and_workbook_reject_inconsistent_parent_tenant_stamps(feature_db):
    c=feature_db();seed_attempt(c)
    assert grading.reviewed_program_marks(c.cursor(),1,26,2) is not None
    assert len(workbook.cohort_attempts(c.cursor()))==1
    c.execute('UPDATE lms_final_exam_applications SET institute_id=8 WHERE id=1')
    assert grading.reviewed_program_marks(c.cursor(),1,26,2) is None
    assert not workbook.cohort_attempts(c.cursor())
    c.close()

def test_concurrent_manual_confirmations_create_only_one_application(feature_db,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.setattr(schedule,'log_activity',lambda **kw:None)
    def confirm(_):
        c=feature_db()
        try:
            _,ids=schedule.apply_manual_schedule(c,2,3,date.today().isoformat(),10)
            c.commit();return ids
        finally:c.close()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(confirm,range(2)))
    assert results[0]==results[1]
    c=feature_db();assert c.execute('SELECT COUNT(*) n FROM lms_final_exam_applications').fetchone()['n']==1;c.close()

def test_expiry_housekeeping_cannot_complete_other_institute_batches_or_students(feature_db,monkeypatch):
    from modules.attendance import routes as attendance
    c=feature_db();raw=getattr(c,'_conn',c)
    raw.cursor().execute('ALTER TABLE batches ADD COLUMN updated_at VARCHAR(40)')
    raw.cursor().execute('ALTER TABLE student_batches ADD COLUMN updated_at VARCHAR(40)')
    c.execute("UPDATE batches SET end_date='2000-01-01' WHERE id=1")
    c.execute("INSERT INTO batches(id,branch_id,batch_name,status,end_date) VALUES(8,8,'Foreign','active','2000-01-01')")
    c.execute("INSERT INTO student_batches(student_id,batch_id,status) VALUES(1,1,'active'),(8,8,'active'),(8,1,'active')")
    c.commit()
    app=Flask('expiry-scope');app.secret_key='test'
    monkeypatch.setattr(attendance,'get_current_institute_id',lambda **kw:2)
    with app.test_request_context('/'):
        from flask import session
        session['institute_id']=2
        attendance.auto_complete_expired_batches(c)
    assert c.execute('SELECT status FROM batches WHERE id=1').fetchone()['status']=='completed'
    assert c.execute('SELECT status FROM batches WHERE id=8').fetchone()['status']=='active'
    assert c.execute('SELECT status FROM student_batches WHERE student_id=1 AND batch_id=1').fetchone()['status']=='completed'
    assert {row['status'] for row in c.execute('SELECT status FROM student_batches WHERE student_id=8').fetchall()}=={'active'}
    c.close()
