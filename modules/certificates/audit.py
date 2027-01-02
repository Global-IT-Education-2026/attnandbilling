import datetime

def log_certificate_action(conn, certificate_id, action, performed_by=None, previous_status=None,
                           new_status=None, reason=None, ip_address=None, user_agent=None, *,
                           institute_id=None):
    """
    Creates an audit log entry in the certificate_audit_logs table.
    Designed to run as part of an active database transaction.
    """
    cur = conn.cursor()
    now = datetime.datetime.now().isoformat(timespec="seconds")
    institute_column = ", institute_id" if institute_id is not None else ""
    institute_placeholder = ", ?" if institute_id is not None else ""
    cur.execute(f"""
        INSERT INTO certificate_audit_logs (
            certificate_id,
            action,
            previous_status,
            new_status,
            reason,
            performed_by,
            ip_address,
            user_agent,
            created_at{institute_column}
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?{institute_placeholder})
    """, (
        certificate_id,
        action,
        previous_status,
        new_status,
        reason,
        performed_by,
        ip_address,
        user_agent,
        now,
        *((institute_id,) if institute_id is not None else ()),
    ))
