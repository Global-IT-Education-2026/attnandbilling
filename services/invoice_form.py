"""Reconciled invoice booking rules, independent of a student's training branch."""
from services.billing_scope import all_branches


def load_booking_branches(conn, institute_id, actor=None):
    sql = 'SELECT id,branch_name FROM branches WHERE institute_id=? AND is_active=1'
    params = [institute_id]
    if actor is not None and not all_branches(actor):
        sql += ' AND id=?'
        params.append(actor['branch_id'])
    return [dict(row) for row in conn.execute(sql+' ORDER BY branch_name', params).fetchall()]


def require_booking_branch(conn, institute_id, raw_branch_id):
    try:
        branch_id = int(raw_branch_id)
    except (TypeError, ValueError):
        raise ValueError('Choose an invoice booking branch.') from None
    if not conn.execute('SELECT id FROM branches WHERE id=? AND institute_id=? AND is_active=1',
                        (branch_id, institute_id)).fetchone():
        raise ValueError('Choose an active invoice booking branch for this institute.')
    return branch_id
