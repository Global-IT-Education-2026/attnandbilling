"""Real billing routes on disposable SQLite/MySQL databases; no production data."""
import json
from types import SimpleNamespace

from flask import Flask
import pytest

from modules.billing import routes as billing
from services import billing_scope, invoice_form
from test_erp_accuracy import connection, release_connection, mysql_server


def ddl(conn, sql):
    raw=getattr(conn,'_conn',conn)
    cursor=raw.cursor();cursor.execute(sql)


@pytest.fixture
def web(release_connection,monkeypatch):
    connect=release_connection
    c=connect()
    ddl(c,'ALTER TABLE invoices ADD COLUMN sms_sent_at VARCHAR(40)')
    c.execute('UPDATE users SET can_view_all_branches=0 WHERE id=11')
    c.execute("INSERT INTO branches(id,institute_id,branch_name,branch_code,is_active,created_at) VALUES(9,7,'Inactive','OLD',0,'2026-04-01')")
    c.execute("INSERT INTO students(id,institute_id,student_code,full_name,phone,branch_id,joined_date,created_at) VALUES(2,7,'S2','Own branch two','9999999997',2,'2026-04-01','2026-04-01')")
    for ident,branch,course in [(51,1,1),(52,2,1),(58,8,8),(59,1,8)]:
        c.execute("INSERT INTO batches(id,batch_name,course_id,branch_id,status,created_at) VALUES(?,?,?,?,'active','2026-04-01')",(ident,'Batch '+str(ident),course,branch))
    c.commit();c.close()
    app=Flask(__name__);app.config.update(TESTING=True,SECRET_KEY='billing-reconciliation-test')
    app.register_blueprint(billing.billing_bp,url_prefix='/billing')
    app.add_url_rule('/login',endpoint='core.login',view_func=lambda:'login')
    app.add_url_rule('/dashboard',endpoint='core.dashboard',view_func=lambda:'dashboard')
    monkeypatch.setattr(billing,'get_conn',connect)
    monkeypatch.setattr(billing,'get_current_institute_id',lambda **kwargs:7)
    monkeypatch.setattr(billing_scope,'get_current_tenant',lambda:None)
    monkeypatch.setattr(billing,'log_activity',lambda *args,**kwargs:None)
    monkeypatch.setattr(billing,'send_sms',lambda *args,**kwargs:{'success':True})
    monkeypatch.setattr(billing,'_send_invoice_sms_link',lambda *args,**kwargs:False)
    monkeypatch.setattr(billing,'_auto_enable_portal',lambda *args,**kwargs:None)
    monkeypatch.setattr(billing,'_provision_program_access_for_course',lambda *args,**kwargs:None)
    client=app.test_client()
    def login(ident=10,role='admin',**extra):
        with client.session_transaction() as s:
            s.clear();s.update(user_id=ident,role=role,institute_id=7,branch_id=1,can_view_all_branches=True,invoice_form_token='invoice-test',**extra)
    login()
    return SimpleNamespace(app=app,client=client,connect=connect,login=login)


def scalar(web,sql,args=()):
    c=web.connect()
    try:
        row=c.execute(sql,args).fetchone()
        return row[0] if not isinstance(row,dict) else next(iter(row.values()))
    finally:c.close()


@pytest.mark.parametrize('method,path',[
    ('get','/student/8/batches-available'),('post','/student/8/add-to-batch'),
    ('get','/invoice/8'),('get','/invoice/8/print'),('get','/invoice/8/edit'),
    ('get','/receipt/new?invoice_id=8'),('post','/receipt/new?invoice_id=8'),
    ('post','/installment/8/edit'),
])
def test_foreign_record_ids_fail_before_handler_reads_or_writes(web,method,path):
    before=scalar(web,'SELECT COUNT(*) FROM student_batches')
    response=getattr(web.client,method)('/billing'+path,data={'batch_id':51,'invoice_id':1})
    assert response.status_code==404
    assert scalar(web,'SELECT COUNT(*) FROM student_batches')==before


@pytest.mark.parametrize('batch',[58,59])
def test_legacy_enrollment_rejects_foreign_branch_or_course(web,batch):
    response=web.client.post('/billing/student/1/add-to-batch',data={'batch_id':batch})
    assert response.status_code==404
    assert scalar(web,'SELECT COUNT(*) FROM student_batches WHERE student_id=1 AND batch_id=?',(batch,))==0


def test_owned_legacy_enrollment_and_batch_listing(web):
    response=web.client.get('/billing/student/1/batches-available')
    assert response.status_code==200
    rows=response.get_json()['batches']
    assert 51 in {row['id'] for row in rows}
    assert not {52,58,59}&{row['id'] for row in rows}
    assert web.client.post('/billing/student/1/add-to-batch',data={'batch_id':51}).status_code==200
    assert scalar(web,'SELECT COUNT(*) FROM student_batches WHERE student_id=1 AND batch_id=51')==1


def test_staff_scope_uses_fresh_database_flags_not_cookie(web):
    web.login(11,'staff')  # Cookie deliberately claims all-branch access.
    assert web.client.get('/billing/student/1/edit').status_code==403
    assert web.client.post('/billing/invoice/new',data={'student_id':2,'invoice_branch_id':1}).status_code==403
    with web.client.session_transaction() as s:
        assert s['branch_id']==2 and s['can_view_all_branches'] is False


@pytest.mark.parametrize('mutation',[
    'UPDATE users SET is_active=0 WHERE id=10',
    'UPDATE institute_memberships SET is_active=0 WHERE institute_id=7 AND user_id=10',
    "UPDATE users SET role='staff' WHERE id=10",
])
def test_revoked_or_stale_privileges_cannot_enter_billing(web,mutation):
    c=web.connect();c.execute(mutation);c.commit();c.close()
    assert web.client.get('/billing/invoice/1').status_code==403


@pytest.mark.parametrize('extra',[{'platform_account_id':9},{'support_session_id':'test'},{'membership_role':'platform_support'},{'institute_id':8}])
def test_support_and_mismatched_tenants_are_denied(web,extra):
    with web.client.session_transaction() as s:s.update(extra)
    assert web.client.get('/billing/invoice/1').status_code==403


def test_missing_or_fallback_tenant_never_uses_institute_one(web,monkeypatch):
    monkeypatch.setattr(billing,'get_current_institute_id',lambda **kwargs:None)
    assert web.client.get('/billing/invoice/1').status_code==403
    monkeypatch.setattr(billing,'get_current_institute_id',lambda **kwargs:7)
    monkeypatch.setattr(billing_scope,'get_current_tenant',lambda:SimpleNamespace(institute_id=7,resolution_source='compatibility_fallback'))
    assert web.client.get('/billing/invoice/1').status_code==403


@pytest.mark.parametrize('branch',[8,9])
def test_invoice_creation_rejects_foreign_or_inactive_booking_branch(web,branch):
    before=scalar(web,'SELECT COUNT(*) FROM invoices')
    response=web.client.post('/billing/invoice/new',data={'invoice_branch_id':branch,'student_id':1})
    assert response.status_code==400
    assert scalar(web,'SELECT COUNT(*) FROM invoices')==before


def test_booking_branch_is_explicit_without_reassigning_student(web):
    response=web.client.post('/billing/invoice/new',data={
        'form_token':'invoice-test','student_id':'1','invoice_branch_id':'2',
        'invoice_date':'2026-04-04','installment_type':'full','full_due_date':'2026-04-04',
        'item_course_id[]':'1','item_course_name[]':'DFA','item_qty[]':'1',
        'item_rate[]':'500','item_discount[]':'0','admission_mode':'new',
    })
    with web.client.session_transaction() as state: messages=state.get('_flashes',[])
    assert response.status_code==302 and '/invoice/new' not in response.location, messages
    assert scalar(web,'SELECT branch_id FROM students WHERE id=1')==1
    assert scalar(web,'SELECT branch_id FROM invoices WHERE id=(SELECT MAX(id) FROM invoices)')==2
    assert scalar(web,'SELECT COUNT(*) FROM course_admissions WHERE student_id=1 AND origin_branch_id=2')==1


def test_collection_branch_can_differ_from_invoice_origin_without_cross_branch_privilege(web):
    web.login(11,'staff')
    response=web.client.post('/billing/receipt/new?invoice_id=1',data={
        'collection_branch_id':'2','payment_channel':'branch','payment_mode':'cash',
        'receipt_date':'2026-04-02','amount_received':'100','request_key':'own-collection',
    })
    assert response.status_code==302
    assert scalar(web,'SELECT collection_branch_id FROM collection_payments WHERE request_key=?',('own-collection',))==2
    assert scalar(web,'SELECT branch_id FROM invoices WHERE id=1')==1
    # Repeat submission uses the existing idempotent ledger operation.
    web.client.post('/billing/receipt/new?invoice_id=1',data={
        'collection_branch_id':'2','payment_channel':'branch','payment_mode':'cash',
        'receipt_date':'2026-04-02','amount_received':'100','request_key':'own-collection',
    })
    assert scalar(web,'SELECT COUNT(*) FROM receipts WHERE invoice_id=1')==1


def test_malformed_cross_tenant_receipt_parent_is_never_rendered(web):
    c=web.connect()
    c.execute("INSERT INTO receipts(id,institute_id,receipt_no,invoice_id,receipt_date,amount_received,created_by,created_at) VALUES(91,7,'MIXED',8,'2026-04-02',10,10,'2026-04-02')")
    c.commit();c.close()
    for path in ['/receipt/91','/receipt/91/print','/receipt/91/edit']:
        assert web.client.get('/billing'+path).status_code==404


def test_booking_choices_filter_inactive_foreign_and_unauthorized_branches(web):
    c=web.connect()
    try:
        admin={'role':'admin','can_view_all_branches':True,'branch_id':1}
        staff={'role':'staff','can_view_all_branches':False,'branch_id':2}
        assert {r['id'] for r in invoice_form.load_booking_branches(c,7,admin)}=={1,2}
        assert {r['id'] for r in invoice_form.load_booking_branches(c,7,staff)}=={2}
        with pytest.raises(ValueError):invoice_form.require_booking_branch(c,7,9)
    finally:c.close()


def test_course_duration_update_never_changes_another_institute_certificate(web):
    c=web.connect()
    for column,kind in [('course_domain','VARCHAR(100)'),('course_category','VARCHAR(100)'),('show_on_website','INTEGER'),('duration_hours','INTEGER'),('course_slug','VARCHAR(100)')]:
        ddl(c,'ALTER TABLE courses ADD COLUMN '+column+' '+kind)
    ddl(c,'CREATE TABLE certificates (id INTEGER PRIMARY KEY,institute_id INTEGER,course_id INTEGER,snapshot_course_duration VARCHAR(100))')
    c.execute("INSERT INTO certificates VALUES (1,7,1,NULL),(8,8,1,NULL)")
    c.commit();c.close()
    response=web.client.post('/billing/course/1/edit',data={'course_name':'DFA','duration':'120 Hours','fee':'12000'})
    assert response.status_code==302
    assert scalar(web,'SELECT snapshot_course_duration FROM certificates WHERE id=1')=='120 Hours'
    assert scalar(web,'SELECT snapshot_course_duration FROM certificates WHERE id=8') is None


@pytest.mark.parametrize('path',['invoices','receipts','receivables'])
def test_financial_lists_reject_revoked_membership_before_queries(web,path):
    c=web.connect();c.execute('UPDATE institute_memberships SET is_active=0 WHERE user_id=10');c.commit();c.close()
    assert web.client.get('/billing/'+path).status_code==403


def test_receipt_list_and_statistics_exclude_inconsistent_tenant_parents(web,monkeypatch):
    c=web.connect()
    c.execute("INSERT INTO receipts(id,institute_id,receipt_no,invoice_id,receipt_date,amount_received,created_by,created_at) VALUES(91,8,'FOREIGN',1,'2026-04-02',90,10,'2026-04-02')")
    c.execute("INSERT INTO receipts(id,institute_id,receipt_no,invoice_id,receipt_date,amount_received,created_by,created_at) VALUES(92,7,'OWN',1,'2026-04-02',10,80,'2026-04-02')")
    c.commit();c.close()
    captured={}
    def render(template,**values):
        captured.update(values);return 'ok'
    monkeypatch.setattr(billing,'render_template',render)
    assert web.client.get('/billing/receipts?stats_date=2026-04-02').status_code==200
    assert {row['id'] for row in captured['receipts']}=={92}
    assert captured['receipts'][0]['created_by_name'] is None
    assert float(captured['date_stats']['total_amount'])==10


@pytest.mark.parametrize('path',['log','send-sms'])
def test_json_reminders_reject_foreign_installment_before_provider_or_logging(web,path):
    c=web.connect()
    c.execute("INSERT INTO installment_plans(id,invoice_id,installment_no,due_date,amount_due,created_at) VALUES(88,8,1,'2026-04-01',100,'2026-04-01')")
    c.commit();c.close()
    assert web.client.post('/billing/reminder/'+path,json={'installment_id':88,'message_text':'Pay','reminder_type':'due_today'}).status_code==404


def test_receivables_pass_tenant_scoped_deduplicated_links_to_reminders(web,monkeypatch):
    c=web.connect()
    ddl(c,'ALTER TABLE students ADD COLUMN photo_filename VARCHAR(100)')
    ddl(c,'CREATE TABLE leave_requests (student_id INTEGER,status VARCHAR(20),from_date VARCHAR(20),to_date VARCHAR(20))')
    ddl(c,'CREATE TABLE reminder_logs (installment_id INTEGER,institute_id INTEGER,sent_at VARCHAR(40))')
    c.commit();c.close()
    captured={};calls=[]
    monkeypatch.setattr(billing.payment_links,'enabled',lambda inst:inst==7)
    def link(conn,inst,invoice):
        calls.append((inst,invoice));return 'https://example.test/pay/signed-'+str(invoice)
    monkeypatch.setattr(billing.payment_links,'build_link',link)
    def render(template,**values):
        captured.update(values);return 'ok'
    monkeypatch.setattr(billing,'render_template',render)
    assert web.client.get('/billing/receivables').status_code==200
    assert calls==[(7,1)]  # Both overdue installments use the same invoice link.
    assert captured['receivable_payment_links']=={1:'https://example.test/pay/signed-1'}


@pytest.mark.parametrize('path,key',[('/invoice/1','payments'),('/invoice/1/print','receipts')])
def test_invoice_documents_exclude_foreign_receipts_and_creator_names(web,monkeypatch,path,key):
    c=web.connect()
    c.execute("INSERT INTO receipts(id,institute_id,receipt_no,invoice_id,receipt_date,amount_received,created_by,created_at) VALUES(91,8,'FOREIGN',1,'2026-04-02',90,80,'2026-04-02')")
    c.execute("INSERT INTO receipts(id,institute_id,receipt_no,invoice_id,receipt_date,amount_received,created_by,created_at) VALUES(92,7,'OWN',1,'2026-04-02',10,80,'2026-04-02')")
    c.commit();c.close()
    captured={}
    def render(template,**values):
        captured.update(values);return 'ok'
    monkeypatch.setattr(billing,'render_template',render)
    assert web.client.get('/billing'+path).status_code==200
    assert {row['id'] for row in captured[key]}=={92}
    assert captured[key][0]['created_by_name'] in (None,'System')
    assert captured['total_paid']==10
    public=billing._load_invoice_print_context(1,prepared_by_user_id=80)
    assert {row['id'] for row in public['receipts']}=={92}
    assert public['total_paid']==10 and public['prepared_by']=='Administrator'
