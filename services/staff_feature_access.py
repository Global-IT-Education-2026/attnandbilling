"""Fresh tenant membership checks for reconciled staff feature entry points."""
from functools import wraps

from flask import abort, session

from services.billing_scope import require_actor


def staff_feature_access(connection_factory, institute_resolver, *, admin_only=False):
    """Reuse the active identity contract from billing; reject fallback/support access."""
    def decorate(handler):
        @wraps(handler)
        def wrapped(*args, **kwargs):
            conn = connection_factory()
            try:
                actor = require_actor(conn, institute_resolver())
                if admin_only and actor['role'] != 'admin':
                    abort(403)
                session.update(branch_id=actor['branch_id'],
                               can_view_all_branches=bool(actor['can_view_all_branches']))
            finally:
                conn.close()
            return handler(*args, **kwargs)
        return wrapped
    return decorate
