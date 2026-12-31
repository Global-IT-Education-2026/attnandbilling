"""Tenant-scoped website visibility and read-only batch schedule projection."""
from datetime import date, datetime, time, timedelta
from hmac import compare_digest
import re
import sqlite3

from pymysql.err import ProgrammingError

from services.batch_schedule import IST


class VisibilityUnavailable(Exception):
    """The separate visibility table has not been installed."""


SCOPED_BATCH = """
    FROM batches b
    JOIN branches br ON br.id = b.branch_id
    JOIN courses c ON c.id = b.course_id
"""
VISIBILITY_JOIN = """
    JOIN website_batches wb ON wb.batch_id = b.id AND wb.institute_id = br.institute_id
"""
TENANT_SCOPE = "br.institute_id = ? AND c.institute_id = ?"
DATE_FORMAT = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')
TIME_FORMAT = re.compile(r'[0-9]{2}:[0-9]{2}')


def init_sqlite_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS website_batches (
        id INTEGER PRIMARY KEY, institute_id INTEGER NOT NULL, batch_id INTEGER NOT NULL,
        show_on_website INTEGER NOT NULL DEFAULT 0, updated_by INTEGER,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        UNIQUE (institute_id, batch_id)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS website_batch_api_keys (
        id INTEGER PRIMARY KEY, institute_id INTEGER NOT NULL, label TEXT NOT NULL,
        key_hash TEXT NOT NULL UNIQUE, is_active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL, revoked_at TEXT,
        FOREIGN KEY (institute_id) REFERENCES institutes(id)
    )""")


def authenticate(conn, digest):
    row = conn.execute("""SELECT institute_id, key_hash, is_active, revoked_at
                           FROM website_batch_api_keys WHERE key_hash = ?""", (digest,)).fetchone()
    matches = compare_digest(digest, row['key_hash'] if row else '0' * 64)
    if matches and row and row['is_active'] == 1 and row['revoked_at'] is None:
        return row['institute_id']
    return None


def _visibility_query(conn, sql, params=()):
    try:
        return conn.execute(sql, params)
    except (sqlite3.OperationalError, ProgrammingError) as exc:
        if exc.args[:1] == (1146,) or str(exc) == 'no such table: website_batches':
            raise VisibilityUnavailable from exc
        raise


def visibility_available(conn):
    try:
        _visibility_query(conn, 'SELECT 1 FROM website_batches WHERE 1 = 0')
    except VisibilityUnavailable:
        return False
    return True


def visible_batch_ids(conn, institute_id, batch_id=None):
    sql = f"""SELECT b.id {SCOPED_BATCH} {VISIBILITY_JOIN}
              WHERE {TENANT_SCOPE} AND wb.show_on_website = 1"""
    params = (institute_id, institute_id)
    if batch_id is not None:
        sql += ' AND b.id = ?'
        params += (batch_id,)
    try:
        return {row['id'] for row in _visibility_query(conn, sql, params).fetchall()}
    except VisibilityUnavailable:
        return None


def set_visibility(conn, institute_id, batch_id, branch_id, user_id, show):
    """Change the flag and audit together within the caller's write transaction."""
    lock = ' FOR UPDATE' if hasattr(conn, '_conn') else ''
    # Lock the batch before reading the flag so two writers also serialize when
    # the side-table row does not exist yet. The batch itself is never modified.
    scoped = conn.execute(f"""SELECT b.id {SCOPED_BATCH}
        WHERE {TENANT_SCOPE} AND b.id = ? AND b.branch_id = ?{lock}""",
        (institute_id, institute_id, batch_id, branch_id)).fetchone()
    if not scoped:
        return False
    key = (institute_id, batch_id)
    previous = _visibility_query(conn, """SELECT show_on_website FROM website_batches
        WHERE institute_id = ? AND batch_id = ?""" + lock, key).fetchone()
    old = bool(previous and previous['show_on_website'])
    if old == show:
        return True

    now = datetime.now(IST).isoformat(timespec='seconds')
    if previous:
        conn.execute("""UPDATE website_batches SET show_on_website = ?, updated_by = ?, updated_at = ?
                        WHERE institute_id = ? AND batch_id = ?""", (int(show), user_id, now, *key))
    else:
        conn.execute("""INSERT INTO website_batches
            (institute_id, batch_id, show_on_website, updated_by, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)""", (*key, int(show), user_id, now, now))
    # Keep the audit insert in this transaction and propagate write failures.
    conn.execute("""INSERT INTO activity_logs
        (institute_id, user_id, branch_id, action_type, module_name, record_id, description, created_at)
        VALUES (?, ?, ?, 'UPDATE', 'attendance', ?, ?, ?)""",
        (institute_id, user_id, branch_id, batch_id,
         f'Show on website: {"on" if old else "off"} -> {"on" if show else "off"}', now))
    return True


def _date(value):
    if type(value) is date:
        return value
    if not isinstance(value, str) or not DATE_FORMAT.fullmatch(value):
        raise ValueError
    return date.fromisoformat(value)


def _time(value):
    if isinstance(value, timedelta):
        # MySQL TIME values may arrive as timedelta objects.
        minutes, remainder = divmod(value.total_seconds(), 60)
        if remainder or not 0 <= minutes < 24 * 60:
            raise ValueError
        return time(int(minutes) // 60, int(minutes) % 60)
    if isinstance(value, time) and not (value.second or value.microsecond or value.tzinfo):
        return value
    if not isinstance(value, str) or not TIME_FORMAT.fullmatch(value):
        raise ValueError
    return time.fromisoformat(value)


def public_schedule(conn, institute_id, today):
    rows = conn.execute(f"""SELECT c.course_name, br.branch_name, b.start_date, b.end_date,
                                   b.start_time, b.end_time
        {SCOPED_BATCH} {VISIBILITY_JOIN}
        WHERE {TENANT_SCOPE} AND br.is_active = 1 AND c.is_active = 1 AND b.status = 'active'
          AND wb.show_on_website = 1 AND b.end_date >= ?
        ORDER BY b.start_date ASC, b.start_time ASC""",
        (institute_id, institute_id, today.isoformat())).fetchall()
    result = []
    for row in rows:
        try:
            start_date = _date(row['start_date'])
            end_date = _date(row['end_date'])
            start_time = _time(row['start_time'])
            end_time = _time(row['end_time'])
        except ValueError:
            continue
        if end_date < max(start_date, today):
            continue
        result.append({
            'course': row['course_name'],
            'branch': row['branch_name'],
            'start_date': start_date.isoformat(),
            'end_date': end_date.isoformat(),
            'start_time': start_time.isoformat(timespec='minutes'),
            'end_time': end_time.isoformat(timespec='minutes'),
        })
    return result
