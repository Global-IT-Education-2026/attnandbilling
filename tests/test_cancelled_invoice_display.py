"""Billing display regressions on disposable databases with synthetic records."""
from contextlib import closing
import re

from flask import session

from modules.billing import routes as billing
from services import finance_ledger as ledger
from test_billing_reconciliation import web
from test_course_fee_components import course_web, profile_web
from test_erp_accuracy import connection, mysql_server, release_connection


def post_receipt(conn, receipt_id, institute_id, invoice_id, amount, actor):
    conn.execute('''INSERT INTO receipts
        (id, institute_id, invoice_id, receipt_no, amount_received, payment_mode, receipt_date, created_at, created_by)
        VALUES (?, ?, ?, ?, ?, 'cash', '2026-05-02', '2026-05-02', ?)''',
        (receipt_id, institute_id, invoice_id, f'TEST-RECEIPT-{receipt_id}', amount, actor))


def cancel_and_reverse(conn):
    conn.execute('UPDATE invoices SET subtotal=11250, discount_amount=0, total_amount=11250 WHERE id=1')
    conn.execute('UPDATE invoices SET subtotal=11000, total_amount=11000 WHERE id=2')
    post_receipt(conn, 101, 7, 1, 11250, 10)
    post_receipt(conn, 102, 7, 2, 11000, 10)
    conn.execute('''INSERT INTO installment_plans (invoice_id, installment_no, due_date, amount_due, created_at)
        VALUES (1,3,'2026-05-03',1250,'2026-04-01'),(2,1,'2026-05-03',11000,'2026-05-01')''')
    conn.execute("UPDATE installment_plans SET remarks='Full payment' WHERE id=1")
    conn.execute("UPDATE installment_plans SET remarks='Fully paid' WHERE id=2")
    conn.execute("UPDATE installment_plans SET remarks='Full payment discussed with staff' WHERE invoice_id=1 AND installment_no=3")
    ledger.sync_installments(conn, 7, 2)
    ledger.adjust(conn, 7, 10, 1, 'cancellation', 11250, '2026-05-03', 'Duplicate invoice', request_key='cancel-test')
    ledger.adjust(conn, 7, 10, 1, 'receipt_reversal', 11250, '2026-05-04', 'Duplicate payment entry',
                  receipt_id=101, request_key='reverse-test')
    conn.commit()


def test_profile_uses_net_ledger_totals_and_active_installments(profile_web):
    with closing(profile_web.connect()) as conn:
        cancel_and_reverse(conn)

    page = profile_web.client.get('/billing/student/1')
    assert page.status_code == 200
    for label, value in [('Total Course Fee', '₹ 11,000.00'), ('Total Paid', '₹ 11,000.00'),
                         ('Pending Balance', '₹ 0.00'), ('Installment Status', '1/1')]:
        assert re.search(rf'{label}</div>(?:(?!profile-summary-value).)*profile-summary-value">{re.escape(value)}</div>',
                         page.text, re.S)
    assert '0 pending' in page.text
    assert 'status-pill cancelled">cancelled</span>' in page.text
    assert 'TEST-RECEIPT-101' in page.text and 'Reversed ₹11250.00' in page.text
    assert '22,250.00' not in page.text


def test_profile_without_ledger_tables(profile_web):
    with closing(profile_web.connect()) as conn:
        conn.execute('DROP TABLE finance_adjustments')
        conn.execute("UPDATE invoices SET status='cancelled' WHERE id=1")
        post_receipt(conn, 102, 7, 2, 2000, 10)
        conn.commit()

    page = profile_web.client.get('/billing/student/1')
    assert page.status_code == 200
    for label, value in [('Total Course Fee', '₹ 6,000.00'), ('Total Paid', '₹ 2,000.00'),
                         ('Pending Balance', '₹ 4,000.00'), ('Installment Status', '0/0')]:
        assert re.search(rf'{label}</div>(?:(?!profile-summary-value).)*profile-summary-value">{re.escape(value)}</div>',
                         page.text, re.S)


def test_cancelled_installments_and_receipt_audit(course_web):
    with closing(course_web.connect()) as conn:
        cancel_and_reverse(conn)
        amounts = ledger.totals(conn, 7, 1)
        assert (amounts['charge'], amounts['cash'], amounts['outstanding']) == (0, 0, 0)
        rows = conn.execute('''SELECT amount_paid, status, remarks FROM installment_plans
            WHERE invoice_id=1 ORDER BY installment_no''').fetchall()
        assert [(row['amount_paid'], row['status'], row['remarks']) for row in rows] == [
            (0, 'pending', None), (0, 'pending', None), (0, 'pending', 'Full payment discussed with staff')]
        # Simulate an existing stale row. Rendering the invoice must not write to it.
        conn.execute("UPDATE installment_plans SET amount_paid=11250,status='paid',remarks='Full payment' WHERE id=1")
        conn.commit()

    client = course_web.client
    page = client.get('/billing/invoice/1')
    assert page.status_code == 200
    assert re.search(r'<td>₹ 0\.00</td>\s*<td>₹ 0\.00</td>\s*<td>cancelled</td>\s*<td>-</td>', page.text)
    assert '<td>Full payment</td>' not in page.text
    assert 'Full payment discussed with staff' in page.text
    assert re.search(r'bg-danger">Reversed ₹11250\.00</strong>\s*<span>2026-05-04 · Duplicate payment entry', page.text)
    assert 'href="/accuracy/?invoice_id=1#post-correction"' in page.text
    assert 'id="post-correction"' in client.get('/accuracy/?invoice_id=1').text
    assert client.post('/billing/invoice/1/edit').location == '/accuracy/?invoice_id=1#post-correction'
    with closing(course_web.connect()) as conn:
        assert conn.execute('SELECT amount_paid FROM installment_plans WHERE id=1').fetchone()['amount_paid'] == 11250

    with course_web.app.app_context():
        token = billing._make_receipt_token(101)
    for path in ('/receipt/101', '/receipt/101/print', '/receipt/101/print?mode=pdf', f'/receipt/download/{token}'):
        receipt = client.get('/billing' + path)
        assert receipt.status_code == 200
        assert re.search(r'<strong>REVERSED ₹11250\.00</strong>\s*<span>2026-05-04 · Duplicate payment entry', receipt.text)
    assert 'role="alert"' not in client.get('/billing/receipt/102/print').text


def test_refund_audit_and_receipts_are_tenant_scoped(course_web, monkeypatch):
    with closing(course_web.connect()) as conn:
        post_receipt(conn, 101, 7, 1, 10000, 10)
        post_receipt(conn, 108, 8, 8, 100, 80)
        ledger.adjust(conn, 8, 80, 8, 'fee_reduction', 25, '2026-05-03', 'Reduce fee', request_key='reduce-test')
        ledger.adjust(conn, 8, 80, 8, 'refund', 25, '2026-05-04', 'Tenant-specific refund',
                      receipt_id=108, request_key='refund-test')
        assert not ledger.receipt_adjustments(conn, 7, 8, receipt_id=108)
        assert not ledger.receipt_adjustments(conn, 8, 1, receipt_id=108)
        assert not ledger.receipt_adjustments(conn, 8, 8, receipt_id=101)
        conn.commit()

    client = course_web.client
    for path in ('/invoice/8', '/receipt/108', '/receipt/108/print'):
        assert client.get('/billing' + path).status_code == 404
    assert client.get('/billing/student/8').status_code == 302
    assert 'Tenant-specific refund' not in client.get('/billing/receipt/101').text

    monkeypatch.setattr(billing, 'get_current_institute_id', lambda **_: session.get('institute_id'))
    with client.session_transaction() as state:
        state.update(user_id=80, institute_id=8, branch_id=8)
    assert client.get('/billing/receipt/101').status_code == 404
    assert client.get('/billing/student/1').status_code == 302
    page = client.get('/billing/receipt/108/print')
    assert page.status_code == 200
    assert re.search(r'<strong>REFUNDED ₹25\.00</strong>\s*<span>2026-05-04 · Tenant-specific refund', page.text)
