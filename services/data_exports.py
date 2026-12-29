"""Fail-closed business exports shared by CSV and Excel downloads."""
from datetime import datetime
import json

from flask import abort, session

from services import finance_ledger as ledger
from services.tenant_context import get_current_tenant


# Explicit columns: schema metadata can remove missing legacy fields, never add new ones.
EXPORT_COLUMNS = {'branches': ('id', 'institute_id', 'branch_name', 'branch_code', 'address', 'is_active', 'created_at',
              'no_of_computers', 'opening_time', 'closing_time'),
 'courses': ('id', 'institute_id', 'course_name', 'duration', 'fee', 'course_type', 'is_active', 'created_at',
             'updated_at', 'course_domain', 'course_category', 'show_on_website', 'duration_hours',
             'course_slug', 'certificate_template_id'),
 'batches': ('id', 'batch_name', 'course_id', 'branch_id', 'start_date', 'end_date', 'start_time', 'end_time',
             'trainer_id', 'status', 'created_at', 'updated_at', 'institute_id'),
 'students': ('id', 'institute_id', 'student_code', 'full_name', 'phone', 'email', 'address', 'joined_date',
              'status', 'gender', 'education_level', 'qualification', 'employment_status', 'branch_id',
              'date_of_birth', 'parent_name', 'parent_contact', 'father_name', 'mother_name',
              'tenth_institution', 'tenth_board', 'tenth_year', 'tenth_percentage', 'puc_institution',
              'puc_board', 'puc_stream', 'puc_year', 'puc_percentage', 'degree_institution',
              'degree_university', 'degree_course', 'degree_year', 'degree_percentage', 'created_at',
              'updated_at', 'student_location', 'photo_filename', 'student_signature_filename',
              'student_signature_date', 'parent_signature_filename', 'parent_signature_date',
              'portal_enabled', 'lead_id', 'pincode', 'locality', 'city', 'state', 'landmark',
              'alternate_phone', 'address_type'),
 'student_batches': ('id', 'student_id', 'batch_id', 'joined_on', 'status', 'created_at', 'updated_at',
                     'uses_own_laptop', 'institute_id'),
 'leads': ('id', 'institute_id', 'name', 'phone', 'whatsapp', 'gender', 'age', 'education_status', 'stream',
           'institute_name', 'career_goal', 'interested_courses', 'lead_source', 'decision_maker',
           'start_timeframe', 'lead_score', 'stage', 'status', 'lost_reason', 'last_contact_date',
           'next_followup_date', 'followup_count', 'lead_location', 'notes', 'is_deleted', 'assigned_to_id',
           'created_at', 'updated_at', 'branch_id', 'conversion_date', 'parent_discussion_status',
           'visit_status', 'email'),
 'followups': ('id', 'institute_id', 'lead_id', 'user_id', 'method', 'outcome', 'note', 'next_followup_date',
               'created_at'),
 'invoices': ('id', 'institute_id', 'invoice_no', 'student_id', 'invoice_date', 'subtotal', 'discount_type',
              'discount_value', 'discount_amount', 'total_amount', 'installment_type', 'notes', 'status',
              'created_by', 'branch_id', 'created_at', 'updated_at', 'sms_sent_at'),
 'invoice_items': ('id', 'invoice_id', 'course_id', 'description', 'quantity', 'unit_price', 'discount',
                   'line_total', 'created_at', 'institute_id'),
 'installment_plans': ('id', 'invoice_id', 'installment_no', 'due_date', 'amount_due', 'amount_paid',
                       'status', 'remarks', 'created_at', 'updated_at', 'institute_id'),
 'receipts': ('id', 'institute_id', 'receipt_no', 'invoice_id', 'receipt_date', 'amount_received',
              'payment_mode', 'notes', 'created_by', 'created_at', 'sms_sent_at'),
 'bad_debt_writeoffs': ('id', 'institute_id', 'reference_no', 'invoice_id', 'amount_written_off',
                        'paid_amount', 'reason', 'student_status_at_writeoff', 'authorized_by',
                        'writeoff_date', 'notes', 'created_at', 'updated_at'),
 'expenses': ('id', 'institute_id', 'expense_date', 'branch_id', 'category_id', 'title', 'amount',
              'payment_mode', 'reference_no', 'notes', 'created_by', 'created_at', 'updated_at'),
 'expense_categories': ('id', 'category_name', 'is_active', 'created_at', 'institute_id'),
 'attendance_records': ('id', 'attendance_date', 'student_id', 'batch_id', 'branch_id', 'status', 'remarks',
                        'marked_by', 'created_at', 'updated_at', 'institute_id'),
 'certificates': ('id', 'certificate_number', 'student_id', 'course_id', 'program_id', 'template_id',
                  'snapshot_student_name', 'snapshot_student_reg', 'snapshot_course_name',
                  'snapshot_course_duration', 'snapshot_grade', 'snapshot_completion_date', 'issue_date',
                  'score', 'status', 'notes', 'created_by', 'created_at', 'updated_at', 'institute_id'),
 'users': ('id', 'full_name', 'username', 'role', 'phone', 'branch_id', 'is_active', 'created_at')}

FILTERS = {
    'branches': 't.institute_id = ?',
    'courses': 't.institute_id = ?',
    'batches': 't.branch_id IN (SELECT id FROM branches WHERE institute_id = ?)',
    'students': 't.institute_id = ?',
    'student_batches': '''t.student_id IN (SELECT id FROM students WHERE institute_id = ?)
        AND t.batch_id IN (SELECT b.id FROM batches b JOIN branches br ON br.id=b.branch_id WHERE br.institute_id = ?)''',
    'leads': 't.institute_id = ?',
    'followups': 't.lead_id IN (SELECT id FROM leads WHERE institute_id = ?)',
    'invoices': 't.institute_id = ?',
    'invoice_items': 't.invoice_id IN (SELECT id FROM invoices WHERE institute_id = ?)',
    'installment_plans': 't.invoice_id IN (SELECT id FROM invoices WHERE institute_id = ?)',
    'receipts': 't.institute_id = ?',
    'bad_debt_writeoffs': 't.institute_id = ?',
    'expenses': 't.institute_id = ?',
    'expense_categories': 't.institute_id = ?',
    'attendance_records': '''t.student_id IN (SELECT id FROM students WHERE institute_id = ?)
        AND t.batch_id IN (SELECT b.id FROM batches b JOIN branches br ON br.id=b.branch_id WHERE br.institute_id = ?)
        AND t.branch_id IN (SELECT id FROM branches WHERE institute_id = ?)''',
    'certificates': 't.student_id IN (SELECT id FROM students WHERE institute_id = ?)',
    'users': 't.institute_id = ?',
}


def export_identity(institute_id):
    """No institute fallback and no implicit platform-support export permission."""
    tenant = get_current_tenant()
    if (tenant is not None and (tenant.institute_id != institute_id
                               or tenant.resolution_source.endswith('_fallback'))):
        abort(403)
    if (not isinstance(institute_id, int) or isinstance(institute_id, bool) or institute_id <= 0
            or session.get('institute_id') != institute_id
            or not session.get('user_id') or session.get('role') != 'admin'
            or session.get('platform_account_id') or session.get('support_session_id')
            or session.get('membership_role') == 'platform_support'):
        abort(403)
    return institute_id, session['user_id']


def require_export_admin(conn, institute_id):
    institute_id, actor_id = export_identity(institute_id)
    actor = conn.execute('''SELECT u.id FROM users u
        JOIN institute_memberships m ON m.user_id=u.id AND m.institute_id=u.institute_id
        WHERE u.id=? AND u.institute_id=? AND u.role='admin' AND u.is_active=1
          AND m.membership_role='institute_admin' AND m.is_active=1''',
        (actor_id, institute_id)).fetchone()
    if not actor:
        abort(403)
    return actor_id


def safe_cell(value):
    if isinstance(value, (bytes, bytearray)):
        return '<binary>'
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    if isinstance(value, str) and (value.lstrip(' \t\r\n\ufeff').startswith(('=', '+', '-', '@'))
                                   or value.startswith(('\t', '\r', '\n'))):
        return "'" + value
    return value


def _columns(conn, table):
    # The table value comes only from EXPORT_COLUMNS, never unchecked request text.
    if hasattr(conn, '_conn'):
        rows = conn.execute('''SELECT COLUMN_NAME FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?''', (table,)).fetchall()
        return {r['COLUMN_NAME'] for r in rows}
    return {r[1] for r in conn.execute(f'PRAGMA table_info(`{table}`)').fetchall()}


def load_table_export(conn, table_name, institute_id):
    if table_name not in EXPORT_COLUMNS:
        abort(403)
    # Resolve back to a constant key before using it as an SQL identifier.
    table = next(name for name in EXPORT_COLUMNS if name == table_name)
    available = _columns(conn, table)
    columns = [c for c in EXPORT_COLUMNS[table] if c in available]
    if not columns:
        raise ValueError('An export table is unavailable.')
    where = FILTERS[table]
    if 'institute_id' in available and 't.institute_id' not in where:
        where += ' AND t.institute_id = ?'
    params = [institute_id] * where.count('?')
    joins = ''
    select = []
    output_columns = []
    for column in columns:
        if table in ('invoices', 'receipts') and column in ('institute_id', 'created_by'):
            continue
        if table == 'expenses' and column == 'institute_id':
            continue
        if table == 'expenses' and column in ('branch_id', 'category_id'):
            alias, expression = (('branch_name', 'b.branch_name') if column == 'branch_id'
                                 else ('category_name', 'ec.category_name'))
            select.append(expression + ' AS ' + alias)
            output_columns.append(alias)
        else:
            select.append(f't.`{column}`')
            output_columns.append(column)
    if table == 'expenses':
        joins += ''' LEFT JOIN branches b ON b.id=t.branch_id AND b.institute_id=t.institute_id
            LEFT JOIN expense_categories ec ON ec.id=t.category_id AND ec.institute_id=t.institute_id'''
        if ledger.available(conn):
            where += ' AND ' + ledger.noncash_expense_sql('t')
    if table in ('invoices', 'receipts', 'expenses'):
        if table != 'expenses':
            if 'created_by' in available:
                joins += ' LEFT JOIN users u ON u.id=t.created_by AND u.institute_id=t.institute_id'
                select.append("COALESCE(NULLIF(u.full_name,''),u.username) AS created_by_name")
            else:
                select.append('NULL AS created_by_name')
            output_columns.append('created_by_name')
        joins += ' LEFT JOIN institutes inst ON inst.id=t.institute_id'
        select.append('inst.name AS institute_name')
        output_columns.append('institute_name')
    has_ledger = table in ('invoices', 'receipts') and ledger.available(conn)
    if table == 'invoices':
        output_columns.append('total_written_off')
        if not has_ledger:
            joins += ''' LEFT JOIN (SELECT invoice_id,institute_id,SUM(amount_written_off) AS total_written_off
                FROM bad_debt_writeoffs WHERE institute_id=? GROUP BY invoice_id,institute_id) w
                ON w.invoice_id=t.id AND w.institute_id=t.institute_id'''
            params.insert(0, institute_id)
            select.append('ROUND(COALESCE(w.total_written_off,0),2) AS total_written_off')
    if table == 'receipts' and has_ledger:
        joins += ''' LEFT JOIN receipt_details d ON d.receipt_id=t.id AND d.institute_id=t.institute_id
            LEFT JOIN collection_payments p ON p.id=d.payment_id AND p.institute_id=t.institute_id'''
        extras = {'collection_branch_id':'p.collection_branch_id',
                  'payment_channel':"COALESCE(p.payment_channel,'unresolved')",
                  'payment_date':'p.payment_date', 'payment_reference':'p.payment_reference',
                  'date_source':"COALESCE(p.date_source,'legacy_unresolved')"}
        select.extend(expression + ' AS ' + name for name, expression in extras.items())
        output_columns.extend(extras)
    order = 't.expense_date,t.id' if table == 'expenses' else 't.id'
    rows = [dict(row) for row in conn.execute(
        f"SELECT {','.join(select)} FROM `{table}` t {joins} WHERE {where} ORDER BY {order}", params).fetchall()]
    if table == 'invoices' and has_ledger:
        output_columns.extend(('outstanding_amount', 'credit_amount', 'net_receipts', 'net_writeoffs'))
        for row in rows:
            totals = ledger.totals(conn, institute_id, row['id'])
            row.update(outstanding_amount=totals['outstanding']/100, credit_amount=totals['credit']/100,
                       net_receipts=totals['cash']/100, net_writeoffs=totals['written_off']/100,
                       total_written_off=totals['written_off']/100)
    return {'columns':output_columns, 'data':rows}


def audit_export(conn, institute_id, actor_id, tables, file_format):
    """A failed audit insert must prevent the download; do not swallow failures."""
    conn.execute('''INSERT INTO activity_logs
        (institute_id,user_id,branch_id,action_type,module_name,record_id,description,created_at)
        VALUES (?,?,?,'export','data_exports',NULL,?,?)''',
        (institute_id, actor_id, session.get('branch_id'),
         json.dumps({'format':file_format, 'tables':list(tables)}, separators=(',', ':')),
         datetime.now().isoformat(timespec='seconds')))
