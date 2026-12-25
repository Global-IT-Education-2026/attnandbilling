"""Adversarial export tests: independent tenant fixtures and future secret columns."""
import csv
import io
import json
import sqlite3
import uuid
from types import SimpleNamespace

from flask import Flask
from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader
from openpyxl import load_workbook
import pytest

from db import MySQLConnectionWrapper
from modules.import_export import routes as excel
from modules.reports import routes as reports
from services import data_exports
from mysql_fixture import mysql_server


TABLES = ('branches','courses','batches','students','student_batches','leads','followups',
          'invoices','invoice_items','installment_plans','receipts','bad_debt_writeoffs',
          'expenses','expense_categories','attendance_records','certificates','users')
SCHEMA = '''
CREATE TABLE institutes (id INTEGER PRIMARY KEY,name TEXT);
INSERT INTO institutes VALUES (7,'My Institute'),(16,'FOREIGN_LEAK');
CREATE TABLE branches (id INTEGER PRIMARY KEY,institute_id INTEGER,branch_name TEXT,is_active INTEGER);
INSERT INTO branches VALUES (7,7,'+Branch',1),(16,16,'FOREIGN_LEAK',1);
CREATE TABLE courses (id INTEGER PRIMARY KEY,institute_id INTEGER,course_name TEXT);
INSERT INTO courses VALUES (7,7,'Course'),(16,16,'FOREIGN_LEAK');
CREATE TABLE batches (id INTEGER PRIMARY KEY,institute_id INTEGER,branch_id INTEGER,batch_name TEXT);
INSERT INTO batches VALUES (7,7,7,'Batch'),(16,16,16,'FOREIGN_LEAK'),(99,16,7,'FOREIGN_LEAK');
CREATE TABLE students (id INTEGER PRIMARY KEY,institute_id INTEGER,branch_id INTEGER,student_code TEXT,full_name TEXT,gender TEXT);
INSERT INTO students VALUES (7,7,7,'REG-7','=1+1','Prefer not to say'),(16,16,16,'OTHER','FOREIGN_LEAK','Other');
CREATE TABLE student_batches (id INTEGER PRIMARY KEY,institute_id INTEGER,student_id INTEGER,batch_id INTEGER,status TEXT);
INSERT INTO student_batches VALUES (7,7,7,7,'active'),(16,16,16,16,'FOREIGN_LEAK'),(99,7,7,16,'FOREIGN_LEAK'),(98,7,16,7,'FOREIGN_LEAK');
CREATE TABLE leads (id INTEGER PRIMARY KEY,institute_id INTEGER,name TEXT,gender TEXT);
INSERT INTO leads VALUES (7,7,'Lead','Prefer not to say'),(16,16,'FOREIGN_LEAK','Other');
CREATE TABLE followups (id INTEGER PRIMARY KEY,institute_id INTEGER,lead_id INTEGER,note TEXT);
INSERT INTO followups VALUES (7,7,7,'Follow-up'),(16,16,16,'FOREIGN_LEAK'),(99,16,7,'FOREIGN_LEAK');
CREATE TABLE users (id INTEGER PRIMARY KEY,institute_id INTEGER,full_name TEXT,username TEXT,role TEXT,is_active INTEGER,branch_id INTEGER);
INSERT INTO users VALUES (10,7,'@Admin','admin','admin',1,7),(11,7,'Staff','staff','staff',1,7),(20,16,'FOREIGN_LEAK','foreign','admin',1,7);
CREATE TABLE institute_memberships (id INTEGER PRIMARY KEY,institute_id INTEGER,user_id INTEGER,membership_role TEXT,is_active INTEGER);
INSERT INTO institute_memberships VALUES (1,7,10,'institute_admin',1),(2,7,11,'staff',1),(3,16,20,'institute_admin',1);
CREATE TABLE invoices (id INTEGER PRIMARY KEY,institute_id INTEGER,student_id INTEGER,invoice_no TEXT,total_amount NUMERIC,created_by INTEGER);
INSERT INTO invoices VALUES (7,7,7,'INV-7',100,10),(16,16,16,'FOREIGN_LEAK',500,20);
CREATE TABLE invoice_items (id INTEGER PRIMARY KEY,institute_id INTEGER,invoice_id INTEGER,description TEXT,line_total NUMERIC);
INSERT INTO invoice_items VALUES (7,7,7,'Course',100),(16,16,16,'FOREIGN_LEAK',500),(99,16,7,'FOREIGN_LEAK',500);
CREATE TABLE installment_plans (id INTEGER PRIMARY KEY,institute_id INTEGER,invoice_id INTEGER,amount_due NUMERIC);
INSERT INTO installment_plans VALUES (7,7,7,100),(16,16,16,500),(99,16,7,500);
CREATE TABLE receipts (id INTEGER PRIMARY KEY,institute_id INTEGER,invoice_id INTEGER,receipt_no TEXT,amount_received NUMERIC,created_by INTEGER);
INSERT INTO receipts VALUES (7,7,7,'REC-7',50,10),(16,16,16,'FOREIGN_LEAK',500,20);
CREATE TABLE bad_debt_writeoffs (id INTEGER PRIMARY KEY,institute_id INTEGER,invoice_id INTEGER,amount_written_off NUMERIC,reason TEXT);
INSERT INTO bad_debt_writeoffs VALUES (7,7,7,10,'Reason'),(16,16,16,500,'FOREIGN_LEAK');
CREATE TABLE expense_categories (id INTEGER PRIMARY KEY,institute_id INTEGER,category_name TEXT);
INSERT INTO expense_categories VALUES (7,7,'Rent'),(16,16,'FOREIGN_LEAK');
CREATE TABLE expenses (id INTEGER PRIMARY KEY,institute_id INTEGER,branch_id INTEGER,category_id INTEGER,expense_date TEXT,title TEXT,amount NUMERIC);
INSERT INTO expenses VALUES (7,7,7,7,'2026-12-01','Office',100),(16,16,16,16,'2026-12-01','FOREIGN_LEAK',500);
CREATE TABLE attendance_records (id INTEGER PRIMARY KEY,institute_id INTEGER,student_id INTEGER,batch_id INTEGER,branch_id INTEGER,status TEXT);
INSERT INTO attendance_records VALUES (7,7,7,7,7,'present'),(16,16,16,16,16,'FOREIGN_LEAK'),(99,7,7,16,16,'FOREIGN_LEAK'),(98,7,16,7,7,'FOREIGN_LEAK');
CREATE TABLE certificates (id INTEGER PRIMARY KEY,institute_id INTEGER,student_id INTEGER,certificate_number TEXT);
INSERT INTO certificates VALUES (7,7,7,'CERT-7'),(16,16,16,'FOREIGN_LEAK'),(99,16,7,'FOREIGN_LEAK'),(98,7,16,'FOREIGN_LEAK');
CREATE TABLE activity_logs (id INTEGER PRIMARY KEY,institute_id INTEGER,user_id INTEGER,branch_id INTEGER,action_type TEXT,module_name TEXT,record_id INTEGER,description TEXT,created_at TEXT);
CREATE TABLE platform_accounts (id INTEGER PRIMARY KEY,institute_id INTEGER,password_hash TEXT);
INSERT INTO platform_accounts VALUES (1,7,'PLATFORM_PASSWORD_MUST_NEVER_EXPORT');
CREATE TABLE tenant_settings (id INTEGER PRIMARY KEY,institute_id INTEGER,value TEXT);
INSERT INTO tenant_settings VALUES (1,7,'SYSTEM_TABLE_MUST_NEVER_EXPORT');
'''


@pytest.fixture
def database(tmp_path):
    path = tmp_path/'exports.db'
    def connect():
        conn=sqlite3.connect(path);conn.row_factory=sqlite3.Row
        return conn
    conn=connect();conn.executescript(SCHEMA)
    for table in TABLES:
        for column in ('password_hash','password_changed_at','sms_token','future_secret_token',
                       'payment_session_id','otp_code','new_unapproved_business_column'):
            conn.execute(f'ALTER TABLE {table} ADD COLUMN {column} TEXT')
            conn.execute(f"UPDATE {table} SET {column}='UNAPPROVED_COLUMN_MUST_NEVER_EXPORT'")
    conn.commit();conn.close()
    return connect


def make_web(database,monkeypatch):
    from pathlib import Path
    app=Flask(__name__)
    app.config.update(TESTING=True,SECRET_KEY='safe-export-test')
    app.jinja_loader=ChoiceLoader([DictLoader({'base.html':'{% block content %}{% endblock %}'}),
        FileSystemLoader(str(Path(__file__).resolve().parents[1]/'templates'))])
    app.jinja_env.globals['csrf_token']=lambda:'test-token'
    app.register_blueprint(excel.import_export_bp,url_prefix='/import-export')
    app.register_blueprint(reports.reports_bp,url_prefix='/reports')
    app.add_url_rule('/login',endpoint='core.login',view_func=lambda:'login')
    app.add_url_rule('/dashboard',endpoint='core.dashboard',view_func=lambda:'dashboard')
    for module in (excel,reports):
        monkeypatch.setattr(module,'get_conn',database)
        monkeypatch.setattr(module,'get_current_institute_id',lambda **kwargs:7)
    client=app.test_client()
    with client.session_transaction() as state:
        state.update(user_id=10,institute_id=7,role='admin',membership_role='institute_admin',branch_id=7)
    return app,client


@pytest.fixture
def web(database,monkeypatch):
    return make_web(database,monkeypatch)


def assert_clean(columns,rows):
    assert not any(any(term in name.lower() for term in ('password','token','secret','otp','session_id')) for name in columns)
    assert 'new_unapproved_business_column' not in columns
    assert 'FOREIGN_LEAK' not in str(rows)
    assert 'MUST_NEVER_EXPORT' not in str(rows)


def check_excel(client):
    response=client.get('/import-export/export/all-tables')
    assert response.status_code==200
    assert response.headers['Cache-Control']=='private, no-store'
    workbook=load_workbook(io.BytesIO(response.data))
    assert set(workbook.sheetnames)==set(TABLES)
    for sheet in workbook:
        rows=list(sheet.values);assert_clean(rows[0],rows[1:])
        ids={row[0] for row in rows[1:]}
        assert ids==({10,11} if sheet.title=='users' else {7}),sheet.title
        assert all(cell.data_type!='f' for row in sheet for cell in row)
    students=list(workbook['students'].values)
    assert "'=1+1" in students[1]


def test_excel_has_only_approved_tenant_data_and_no_active_formulas(web):
    check_excel(web[1])


@pytest.mark.parametrize('table',TABLES)
def test_each_csv_uses_the_same_column_and_tenant_allowlist(web,table):
    response=web[1].get('/reports/export/'+table)
    assert response.status_code==200
    reader=csv.DictReader(io.StringIO(response.data.decode('utf-8-sig')))
    rows=list(reader);assert_clean(reader.fieldnames,rows)
    assert {int(row['id']) for row in rows}==({10,11} if table=='users' else {7})
    if table=='students':assert rows[0]['full_name']=="'=1+1"


@pytest.mark.parametrize('name',['platform_accounts','tenant_settings','activity_logs','backup_data','students WHERE 1=1','unknown'])
def test_unlisted_csv_tables_are_denied(web,name):
    assert web[1].get('/reports/export/'+name).status_code==403


@pytest.mark.parametrize('path',['/import-export/export/all-tables','/reports/export/students'])
@pytest.mark.parametrize('session_changes',[{'user_id':None},{'role':'staff'},
    {'user_id':11,'role':'admin'},{'institute_id':16},{'user_id':20},
    {'platform_account_id':1},{'support_session_id':1},{'membership_role':'platform_support'}])
def test_session_and_fresh_account_checks_deny_exports(web,path,session_changes):
    with web[1].session_transaction() as state:state.update(session_changes)
    assert web[1].get(path).status_code==403


@pytest.mark.parametrize('sql',["UPDATE users SET is_active=0 WHERE id=10",
    "UPDATE users SET role='staff' WHERE id=10",'UPDATE institute_memberships SET is_active=0 WHERE user_id=10'])
def test_revoked_admin_cannot_export_with_an_old_session(database,web,sql):
    conn=database();conn.execute(sql);conn.commit();conn.close()
    for path in ('/import-export/export/all-tables','/reports/export/students'):
        assert web[1].get(path).status_code==403


def test_unresolved_and_compatibility_fallback_tenants_fail_closed(web,monkeypatch):
    for module in (excel,reports):monkeypatch.setattr(module,'get_current_institute_id',lambda:None)
    assert web[1].get('/import-export/export/all-tables').status_code==403
    assert web[1].get('/reports/export/students').status_code==403
    for module in (excel,reports):monkeypatch.setattr(module,'get_current_institute_id',lambda:7)
    monkeypatch.setattr(data_exports,'get_current_tenant',lambda:SimpleNamespace(institute_id=7,resolution_source='compatibility_fallback'))
    assert web[1].get('/import-export/export/all-tables').status_code==403
    assert web[1].get('/reports/export/students').status_code==403


def test_exports_are_audited_and_audit_failure_prevents_download(database,web):
    web[1].get('/import-export/export/all-tables')
    web[1].get('/reports/export/students')
    conn=database();rows=conn.execute('SELECT institute_id,user_id,description FROM activity_logs ORDER BY id').fetchall()
    assert len(rows)==2
    assert all(row['institute_id']==7 and row['user_id']==10 for row in rows)
    assert set(json.loads(rows[0]['description'])['tables'])==set(TABLES)
    assert json.loads(rows[1]['description'])=={'format':'csv','tables':['students']}
    conn.execute('DROP TABLE activity_logs');conn.commit();conn.close()
    for path in ('/import-export/export/all-tables','/reports/export/students'):
        response=web[1].get(path)
        assert response.status_code==302 and 'Content-Disposition' not in response.headers


@pytest.mark.parametrize('value',['=1+1','+cmd','-cmd','@SUM(1,2)','   =1','\tformula','\rformula','\nformula','\ufeff=1'])
def test_formula_text_is_neutralized_in_both_formats(web,database,value):
    conn=database();conn.execute('UPDATE students SET full_name=? WHERE id=7',(value,));conn.commit();conn.close()
    response=web[1].get('/reports/export/students')
    assert list(csv.DictReader(io.StringIO(response.data.decode('utf-8-sig'))))[0]['full_name']=="'"+value
    response=web[1].get('/import-export/export/all-tables')
    sheet=load_workbook(io.BytesIO(response.data))['students']
    col=[cell.value for cell in sheet[1]].index('full_name')+1
    assert sheet.cell(2,col).value==("'"+value).replace("\r","\n") and sheet.cell(2,col).data_type=='s'


@pytest.fixture
def mysql_database(database,mysql_server):
    import pymysql
    options=dict(mysql_server);name='test_safe_exports_'+uuid.uuid4().hex[:12]
    admin=pymysql.connect(**options)
    with admin.cursor() as cur:cur.execute('CREATE DATABASE '+name)
    options['database']=name;raw=pymysql.connect(**options);source=database()
    try:
        with raw.cursor() as cur:
            for statement in source.iterdump():
                if statement.startswith(('BEGIN','COMMIT')):continue
                statement=statement.replace('INTEGER PRIMARY KEY','INTEGER PRIMARY KEY AUTO_INCREMENT')
                statement=statement.replace('INSERT INTO "','INSERT INTO `').replace('" VALUES','` VALUES')
                cur.execute(statement)
        raw.commit()
    finally:raw.close();source.close()
    connections=[]
    def connect():
        conn=MySQLConnectionWrapper(pymysql.connect(**options));connections.append(conn);return conn
    try:yield connect
    finally:
        for conn in connections:
            if conn._conn.open:conn.close()
        with admin.cursor() as cur:cur.execute('DROP DATABASE '+name)
        admin.close()


def test_mysql_all_sheets_and_csv_tables_keep_tenant_and_secret_boundaries(mysql_database,monkeypatch):
    app,client=make_web(mysql_database,monkeypatch)
    check_excel(client)
    for table in TABLES:
        test_each_csv_uses_the_same_column_and_tenant_allowlist((app,client),table)
