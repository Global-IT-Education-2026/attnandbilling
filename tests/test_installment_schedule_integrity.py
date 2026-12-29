"""Installment schedule and fixed-cohort repair regressions on disposable databases."""
import io
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from unittest.mock import MagicMock, Mock

from google.cloud.sql import connector as cloud_sql
from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader
import pytest

from modules.baddebt.routes import baddebt_bp
from modules.billing import routes as billing
from modules.reports import routes as reports
from ops import repair_invoice_7_installments as repair
from test_billing_reconciliation import web
from test_erp_accuracy import connection, mysql_server, release_connection


@pytest.fixture
def repair_cli_args():
    return [
        '--instance', 'test-project:test-region:test-instance', '--database', 'test_db',
        '--server-uuid', '00000000-0000-4000-8000-000000000001', '--user', 'test_reader',
        '--manifest-sha256', repair.MANIFEST_DIGEST,
    ]


@pytest.mark.parametrize(('ip_args', 'expected'), [
    ([], cloud_sql.IPTypes.PRIVATE),
    (['--ip-type', 'private'], cloud_sql.IPTypes.PRIVATE),
    (['--ip-type', 'public'], cloud_sql.IPTypes.PUBLIC),
])
def test_repair_cli_passes_ip_type_to_connector(monkeypatch, repair_cli_args, ip_args, expected):
    connector_factory = MagicMock()
    connector = connector_factory.return_value.__enter__.return_value
    transact = Mock(return_value={'state': 'ready'})
    monkeypatch.setattr(cloud_sql, 'Connector', connector_factory)
    monkeypatch.setattr(repair, 'transact', transact)
    monkeypatch.setenv('INSTALLMENT_REPAIR_MYSQL_PASSWORD', 'synthetic-test-only')

    repair.main(repair_cli_args + ip_args)

    connector_factory.assert_called_once_with(ip_type=expected, refresh_strategy='LAZY', timeout=15)
    connector.connect.assert_called_once()
    assert transact.call_args.args[1] == 'dry-run'
    connector.connect.return_value.close.assert_called_once_with()


def test_repair_cli_rejects_invalid_ip_type(monkeypatch, capsys, repair_cli_args):
    connector_factory = Mock()
    monkeypatch.setattr(cloud_sql, 'Connector', connector_factory)

    with pytest.raises(SystemExit) as error:
        repair.main(repair_cli_args + ['--ip-type', 'invalid'])

    assert error.value.code == 2
    assert 'invalid choice' in capsys.readouterr().err
    connector_factory.assert_not_called()


def test_invoice_view_formats_null_installment_remarks(web):
    web.app.register_blueprint(baddebt_bp, url_prefix='/baddebt')
    web.app.jinja_loader = ChoiceLoader([
        DictLoader({'base.html': '{% block title %}{% endblock %}{% block content %}{% endblock %}'}),
        FileSystemLoader(str(Path(__file__).resolve().parents[1] / 'templates')),
    ])
    web.app.jinja_env.filters['format_ist_datetime'] = str
    web.app.jinja_env.globals.update(company={'company_short_name': 'Test'}, csrf_token=lambda: 'test')

    response = web.client.get('/billing/invoice/1')
    assert response.status_code == 200
    assert response.text.count('<td>-</td>') >= 2
    assert '<td>None</td>' not in response.text


def invoice_form(payment_type):
    return {
        'student_id': '1', 'invoice_date': '2026-04-01', 'installment_type': payment_type,
        'item_course_id[]': '1', 'item_qty[]': '1', 'item_rate[]': '10000',
        'item_discount[]': '0', 'full_due_date': '2026-06-01',
        'installment_count': '2', 'due_date_1': '2026-06-01', 'due_date_2': '2026-07-01',
        'amount_due_1': '4000', 'amount_due_2': '6000',
    }


def billing_state(web):
    with closing(web.connect()) as conn:
        invoice = conn.execute('SELECT installment_type,total_amount FROM invoices WHERE id=1').fetchone()
        rows = conn.execute('''SELECT id,amount_due,amount_paid,status FROM installment_plans
            WHERE invoice_id=1 ORDER BY installment_no''').fetchall()
    return invoice['installment_type'], invoice['total_amount'], [
        (row['id'], row['amount_due'], row['amount_paid'], row['status']) for row in rows
    ]


def test_legacy_payment_type_switch_replaces_schedule_and_reallocates_receipt(web, monkeypatch):
    monkeypatch.setattr(billing.ledger, 'available', lambda conn: False)
    with closing(web.connect()) as conn:
        conn.execute("UPDATE invoices SET installment_type='custom' WHERE id=1")
        conn.execute("""INSERT INTO receipts(institute_id,invoice_id,receipt_no,receipt_date,
            amount_received,created_by,created_at) VALUES(7,1,'R1','2026-04-02',5000,10,'2026-04-02')""")
        conn.commit()

    response = web.client.post('/billing/invoice/1/edit', data=invoice_form('full'))
    assert response.location.endswith('/billing/invoice/1')
    assert billing_state(web) == ('full', 10000, [(1, 10000, 5000, 'partially_paid')])

    response = web.client.post('/billing/invoice/1/edit', data=invoice_form('custom'))
    assert response.location.endswith('/billing/invoice/1')
    payment_type, total, rows = billing_state(web)
    assert (payment_type, total) == ('custom', 10000)
    assert [row[1:] for row in rows] == [(4000, 4000, 'paid'), (6000, 1000, 'partially_paid')]


@pytest.mark.parametrize('payment_type, overrides', [
    ('custom', {'amount_due_2': '6000.01'}),
    ('custom', {'amount_due_2': '5999.99'}),
    ('full', {'full_due_date': ''}),
    ('unknown', {}),
])
def test_legacy_invoice_edit_rolls_back_invalid_schedule(web, monkeypatch, payment_type, overrides):
    monkeypatch.setattr(billing.ledger, 'available', lambda conn: False)
    before = billing_state(web)
    response = web.client.post('/billing/invoice/1/edit', data=invoice_form(payment_type) | overrides)
    assert response.location.endswith('/billing/invoice/1/edit')
    assert billing_state(web) == before


def test_legacy_switch_preserves_installments_with_reminder_history(web, monkeypatch):
    monkeypatch.setattr(billing.ledger, 'available', lambda conn: False)
    with closing(web.connect()) as conn:
        conn.execute('CREATE TABLE reminder_logs (installment_id INTEGER, institute_id INTEGER)')
        conn.execute('INSERT INTO reminder_logs VALUES (2,7)')
        conn.commit()
    before = billing_state(web)
    response = web.client.post('/billing/invoice/1/edit', data=invoice_form('full'))
    assert response.location.endswith('/billing/invoice/1/edit')
    with web.client.session_transaction() as state:
        assert 'reminder history' in state['_flashes'][-1][1]
    assert billing_state(web) == before


def test_legacy_single_row_edit_cannot_overschedule(web, monkeypatch):
    monkeypatch.setattr(billing.ledger, 'available', lambda conn: False)
    before = billing_state(web)
    path = '/billing/installment/1/edit'
    web.client.post(path, data={'due_date': '2026-05-01', 'amount_due': '10000'})
    assert billing_state(web) == before

    web.client.post(path, data={'due_date': '2026-05-01', 'amount_due': '4000'})
    with closing(web.connect()) as conn:
        assert str(conn.execute('SELECT due_date FROM installment_plans WHERE id=1').fetchone()['due_date']) == '2026-05-01'


def test_posted_invoice_edit_still_requires_a_dated_correction(web):
    before = billing_state(web)
    response = web.client.post('/billing/invoice/1/edit', data=invoice_form('full'))
    assert response.location == '/accuracy/?invoice_id=1'
    assert billing_state(web) == before


def test_csv_installments_cannot_push_existing_schedule_over_net_total(web, monkeypatch):
    web.app.register_blueprint(reports.reports_bp, url_prefix='/reports')
    monkeypatch.setattr(reports, 'get_conn', web.connect)
    monkeypatch.setattr(reports, 'get_current_institute_id', lambda **kwargs: 7)
    monkeypatch.setattr(reports, 'log_activity', lambda **kwargs: None)
    before = billing_state(web)
    csv = b'invoice_id,installment_no,amount_due,amount,due_date\n1,3,,1,2026-07-01\n'
    response = web.client.post('/reports/upload', data={
        'table_name': 'installment_plans', 'csv_file': (io.BytesIO(csv), 'installments.csv'),
    })
    assert response.location.endswith('/reports/import')
    with web.client.session_transaction() as state:
        assert 'cannot exceed invoice total' in state['_flashes'][-1][1]
    assert billing_state(web) == before


@pytest.fixture
def repair_db(release_connection):
    with closing(release_connection()) as conn:
        conn.execute('UPDATE students SET institute_id=1 WHERE id=1')
        conn.execute('''INSERT INTO invoices (id,institute_id,invoice_no,student_id,branch_id,invoice_date,
            subtotal,total_amount,installment_type,status,created_at,created_by)
            VALUES (7,1,'GIT/B/257',1,1,'2026-04-01',22000,22000,'full','partially_paid','2026-04-01',10)''')
        conn.execute('''INSERT INTO receipts (id,institute_id,invoice_id,receipt_no,receipt_date,amount_received,
            created_by,created_at) VALUES (7,1,7,'REPAIR-R1','2026-04-02',15000,10,'2026-04-02')''')
        conn.execute('''INSERT INTO bad_debt_writeoffs (id,institute_id,invoice_id,amount_written_off,reason,
            writeoff_date,reference_no,created_at) VALUES (7,1,7,12000,'Test','2026-04-03','REPAIR-W1','2026-04-03')''')
        conn.execute('''INSERT INTO finance_adjustments (id,institute_id,invoice_id,kind,amount_paise,
            charge_delta,writeoff_delta,cash_delta,effective_date,recorded_at,created_by,reason,writeoff_id,request_key)
            VALUES ('repair-reversal',1,7,'writeoff_reversal',1200000,0,-1200000,0,'2026-04-04',
                    '2026-04-04',10,'Test reversal',7,'repair-reversal')''')
        for ident, number, due, paid, status, remarks in (
            (172, 1, 22000, 15000, 'partially_paid', None),
            (173, 2, 6000, 0, 'pending', 'Keep this due date'),
            (174, 3, 6000, 6000, 'paid', 'Fully paid'),
        ):
            conn.execute('''INSERT INTO installment_plans(id,invoice_id,installment_no,due_date,amount_due,
                amount_paid,status,remarks,created_at) VALUES (?,7,?,'2026-05-01',?,?,?,?,'2026-04-01')''',
                (ident, number, due, paid, status, remarks))
        target = None
        if hasattr(conn, '_conn'):
            conn.execute('CREATE INDEX repair_test_invoice ON installment_plans(invoice_id)')
            row = conn.execute('SELECT DATABASE() AS db, @@server_uuid AS uuid').fetchone()
            target = dict(database=row['db'], server_uuid=row['uuid'])
        conn.commit()
    return release_connection, target


def save_in_memory(image):
    return sha256(repair.serialize(image)).hexdigest()


def test_guarded_repair_dry_run_apply_repeat_and_inverse(repair_db):
    connect, target = repair_db
    with closing(connect()) as conn:
        original = repair.snapshot(conn)
        protected = repair.protected_digest(conn)
    with closing(connect()) as conn:
        assert repair.transact(conn, target=target)['state'] == 'ready'
    with closing(connect()) as conn:
        assert repair.snapshot(conn) == original
    before = {}

    def capture(image):
        before.update(image)
        return save_in_memory(image)

    with closing(connect()) as conn:
        result = repair.transact(conn, 'apply', target=target, save_before=capture)
    assert result['collectible_paise'] == (0, 100000, 600000)
    with closing(connect()) as conn:
        rows = repair.snapshot(conn)
        assert [row['amount_paid'] for row in rows] == [10000, 5000, 0]
        assert [row['status'] for row in rows] == ['paid', 'partially_paid', 'pending']
        assert [row['remarks'] for row in rows] == ['Fully paid', 'Keep this due date', None]
        assert [row['amount_due'] for row in rows] == [10000, 6000, 6000]
        assert repair.protected_digest(conn) == protected

    with closing(connect()) as conn:
        assert repair.transact(conn, 'apply', target=target, save_before=pytest.fail)['state'] == 'already_repaired'
    with closing(connect()) as conn:
        with pytest.raises(repair.Refused, match='SHA-256'):
            repair.transact(conn, 'rollback', target=target, saved=before, post_digest='0' * 64)
    with closing(connect()) as conn:
        assert repair.transact(conn, 'rollback', target=target, saved=before,
                               post_digest=result['post_sha256'])['state'] == 'rolled_back'
    with closing(connect()) as conn:
        assert repair.snapshot(conn) == original
        assert repair.protected_digest(conn) == protected


@pytest.mark.parametrize('drift', [
    "UPDATE invoices SET total_amount=22001 WHERE id=7",
    "UPDATE installment_plans SET amount_due=6001 WHERE id=174",
    "UPDATE receipts SET amount_received=15001 WHERE id=7",
])
def test_guarded_repair_rejects_drift(repair_db, drift):
    connect, target = repair_db
    with closing(connect()) as conn:
        conn.execute(drift)
        conn.commit()
    with closing(connect()) as conn:
        with pytest.raises(repair.Refused):
            repair.transact(conn, 'apply', target=target, save_before=pytest.fail)


def test_guarded_repair_rolls_back_failed_sync(repair_db, monkeypatch):
    connect, target = repair_db
    with closing(connect()) as conn:
        original = repair.snapshot(conn)
        protected = repair.protected_digest(conn)

    actual_sync = repair.ledger.sync_installments

    def fail_after_sync(*args, **kwargs):
        actual_sync(*args, **kwargs)
        raise RuntimeError('Injected failure')

    monkeypatch.setattr(repair.ledger, 'sync_installments', fail_after_sync)
    with closing(connect()) as conn:
        with pytest.raises(RuntimeError, match='Injected failure'):
            repair.transact(conn, 'apply', target=target, save_before=save_in_memory)
    with closing(connect()) as conn:
        assert repair.snapshot(conn) == original
        assert repair.protected_digest(conn) == protected
