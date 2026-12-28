"""Fresh institute/branch authorization for reconciled billing entry points."""
from functools import wraps

from flask import abort, g, request, session

from services.tenant_context import get_current_tenant


def require_actor(conn, institute_id):
    tenant = get_current_tenant()
    if (type(institute_id) is not int or institute_id <= 0
            or session.get('institute_id') != institute_id
            or not session.get('user_id')
            or session.get('platform_account_id') or session.get('support_session_id')
            or session.get('membership_role') == 'platform_support'
            or (tenant is not None and (tenant.institute_id != institute_id
                or tenant.resolution_source.endswith('_fallback')))):
        abort(403)
    row = conn.execute('''SELECT u.id,u.role,u.branch_id,u.can_view_all_branches,m.membership_role
        FROM users u JOIN institute_memberships m
          ON m.user_id=u.id AND m.institute_id=u.institute_id
        WHERE u.id=? AND u.institute_id=? AND u.is_active=1 AND m.is_active=1
          AND ((u.role='admin' AND m.membership_role='institute_admin')
            OR (u.role='staff' AND m.membership_role='staff'))''',
        (session['user_id'], institute_id)).fetchone()
    if not row or row['role'] != session.get('role'):
        abort(403)
    return dict(row)


def all_branches(actor):
    return actor['role'] == 'admin' or bool(actor['can_view_all_branches'])


def require_branch(conn, institute_id, raw_branch_id, actor, *, active=True):
    try:
        branch_id = int(raw_branch_id)
    except (TypeError, ValueError):
        abort(400, description='Choose an authorized branch.')
    row = conn.execute('SELECT id FROM branches WHERE id=? AND institute_id=?'
                       + (' AND is_active=1' if active else ''),
                       (branch_id, institute_id)).fetchone()
    if not row:
        abort(400, description='Choose an active branch in this institute.')
    if not all_branches(actor) and branch_id != actor['branch_id']:
        abort(403)
    return branch_id


def owned_resource(conn, institute_id, resource, ident):
    # Child tables have no institute_id in production: scope through their owners.
    invoice_scope = '''JOIN students s ON s.id=i.student_id AND s.institute_id=i.institute_id
        WHERE i.institute_id=? AND (i.branch_id IS NULL OR EXISTS
        (SELECT 1 FROM branches b WHERE b.id=i.branch_id AND b.institute_id=i.institute_id))'''
    queries = {
        'students': '''SELECT s.id,s.branch_id FROM students s WHERE s.institute_id=? AND s.id=?''',
        'invoices': 'SELECT i.id,i.branch_id FROM invoices i ' + invoice_scope + ' AND i.id=?',
        'receipts': '''SELECT r.id,i.branch_id FROM receipts r JOIN invoices i
            ON i.id=r.invoice_id AND i.institute_id=r.institute_id ''' + invoice_scope + ' AND r.id=?',
        'installment_plans': '''SELECT p.id,i.branch_id FROM installment_plans p
            JOIN invoices i ON i.id=p.invoice_id ''' + invoice_scope + ' AND p.id=?',
    }
    if resource not in queries:
        raise ValueError('Unsupported billing resource')
    row = conn.execute(queries[resource], (institute_id, ident)).fetchone()
    if not row:
        abort(404)
    return dict(row)


def scoped_billing(connection_factory, institute_resolver, *, resource=None,
                   parameter=None, source='values', branch_limited=False, branch_form=None):
    """Apply the same authorization to reads and writes, before a handler can act.

    Resolvers must return None rather than a default institute. Public signed
    downloads are deliberately outside this staff-only decorator.
    """
    def decorate(handler):
        @wraps(handler)
        def wrapped(*args, **kwargs):
            institute_id = institute_resolver()
            conn = connection_factory()
            try:
                actor = require_actor(conn, institute_id)
                g.billing_actor = actor
                g.billing_institute_id = institute_id
                # Existing handlers must not trust stale branch privileges in a cookie.
                session.update(branch_id=actor['branch_id'],
                               can_view_all_branches=bool(actor['can_view_all_branches']))
                if resource:
                    values = (request.get_json(silent=True) or {}) if source == 'json' else (
                        request.args if source == 'args' else (
                            request.form if request.method == 'POST' else request.args))
                    ident = kwargs.get(parameter, values.get(parameter))
                    if ident is not None:
                        record = owned_resource(conn, institute_id, resource, ident)
                        if branch_limited and not all_branches(actor) and record['branch_id'] != actor['branch_id']:
                            abort(403)
                if request.method == 'POST' and branch_form and request.form.get(branch_form):
                    require_branch(conn, institute_id, request.form[branch_form], actor)
            finally:
                conn.close()
            return handler(*args, **kwargs)
        return wrapped
    return decorate
