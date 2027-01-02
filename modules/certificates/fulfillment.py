import datetime
import sqlite3

import pymysql

from .audit import log_certificate_action


LABELS = {
    "pending_print": "Pending Print",
    "printed": "Printed",
    "distributed": "Distributed",
}
HANDOVER_MODES = {
    "in_person": "In person",
    "representative": "Representative",
    "courier": "Courier",
}
UNAVAILABLE = "Physical tracking is unavailable until the certificate fulfillment migration is applied."
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def tracking_available(conn):
    try:
        conn.execute("SELECT 1 FROM certificate_fulfillment LIMIT 0")
    except sqlite3.OperationalError as exc:
        if str(exc) == "no such table: certificate_fulfillment":
            return False
        raise
    except pymysql.err.ProgrammingError as exc:
        if exc.args[0] == 1146:
            return False
        raise
    return True


def display_date(value):
    return datetime.date.fromisoformat(value[:10]).strftime("%d %b") if value else ""


def _distribution_fields(form, student_name, now, missing_print):
    mode = form.get("handover_mode")
    if mode not in HANDOVER_MODES:
        raise ValueError("Choose a valid handover mode.")

    recipient = form.get("received_by", "").strip()
    if not recipient and mode != "in_person":
        raise ValueError("Enter the recipient's name for a representative or courier handover.")
    recipient = recipient or student_name
    note = form.get("reference_note", "").strip()
    if len(recipient) > 150 or len(note) > 255:
        raise ValueError("Use up to 150 characters for the recipient and 255 for the reference note.")

    today = now.date().isoformat()
    raw_date = form.get("distributed_date", "").strip() or today
    try:
        day = datetime.date.fromisoformat(raw_date)
        if day.isoformat() != raw_date:
            raise ValueError
    except ValueError:
        raise ValueError("Enter a valid distribution date in YYYY-MM-DD format.") from None
    if raw_date > today:
        raise ValueError("Distribution date must be today or earlier (IST).")

    fields = dict(distributed_at=raw_date, handover_mode=mode, received_by=recipient,
                  reference_note=note or None)
    record_print = missing_print and form.get("confirm_print") == "1"
    return fields, record_print


def update_fulfillment(conn, cert, actor, form, ip, user_agent):
    """Apply a transition after the caller has locked the tenant's certificate."""
    key = (cert["institute_id"], cert["id"])
    row = conn.execute(
        "SELECT * FROM certificate_fulfillment WHERE institute_id = ? AND certificate_id = ?"
        + (" FOR UPDATE" if hasattr(conn, "_conn") else ""),
        key,
    ).fetchone()
    previous = row["fulfillment_status"] if row else "pending_print"
    fields = {}
    reason = None
    action = form.get("action")
    now = datetime.datetime.now(IST)
    timestamp = now.isoformat(timespec="seconds")

    if action == "revert":
        reason = form.get("reason", "").strip()
        if not reason:
            raise ValueError("Enter a reason to revert fulfillment.")
        if len(reason) > 255:
            raise ValueError("Use up to 255 characters for the revert reason.")
        if form.get("expected_status", previous) != previous:
            raise ValueError("Fulfillment changed. Reload the list before reverting.")
        if previous == "distributed":
            status = "printed"
            fields.update(distributed_at=None, distributed_by=None, handover_mode=None,
                          received_by=None, reference_note=None)
        elif previous == "printed":
            status = "pending_print"
            fields.update(printed_at=None, printed_by=None, print_count=0)
        else:
            raise ValueError("Pending Print is already the first fulfillment stage.")
        audit_action = "Fulfillment Reverted"
    elif action in ("mark_printed", "reprint"):
        if action == "mark_printed" and previous != "pending_print":
            raise ValueError("This certificate has already advanced past Pending Print. Use Reprint.")
        if action == "reprint" and previous == "pending_print":
            raise ValueError("Mark this certificate printed before reprinting.")
        status = "distributed" if previous == "distributed" else "printed"
        fields.update(printed_at=timestamp, printed_by=actor["id"],
                      print_count=(row["print_count"] if row else 0) + 1)
        audit_action = "Reprinted" if action == "reprint" else "Marked Printed"
    elif action == "mark_distributed":
        if previous == "distributed":
            raise ValueError("Distribution is already recorded.")
        fields, record_print = _distribution_fields(
            form, cert["snapshot_student_name"], now, not row or not row["printed_at"],
        )
        fields["distributed_by"] = actor["id"]
        status = "distributed"
        audit_action = "Marked Distributed"
        reason = f'{HANDOVER_MODES[fields["handover_mode"]]} · {fields["distributed_at"]}'
        if record_print:
            fields.update(printed_at=timestamp, printed_by=actor["id"],
                          print_count=(row["print_count"] if row else 0) + 1)
            reason += " · Print confirmed at handover"
    else:
        raise ValueError("Choose a valid fulfillment action.")

    fields.update(fulfillment_status=status, updated_at=timestamp)
    if row:
        assignments = ", ".join(f"{column} = ?" for column in fields)
        conn.execute(
            f"UPDATE certificate_fulfillment SET {assignments} WHERE institute_id = ? AND certificate_id = ?",
            (*fields.values(), *key),
        )
    else:
        columns = ", ".join(fields)
        placeholders = ", ".join("?" for _ in fields)
        conn.execute(
            f"""INSERT INTO certificate_fulfillment (institute_id, certificate_id, created_at, {columns})
                VALUES (?, ?, ?, {placeholders})""",
            (*key, timestamp, *fields.values()),
        )
    log_certificate_action(
        conn, cert["id"], audit_action, performed_by=actor["id"],
        previous_status=previous, new_status=status, reason=reason,
        ip_address=ip, user_agent=user_agent, institute_id=cert["institute_id"],
    )
    return audit_action
