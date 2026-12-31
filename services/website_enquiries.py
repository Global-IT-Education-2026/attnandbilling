"""Tenant-scoped website enquiry intake and persistence."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from hmac import compare_digest
import re
import sqlite3
from uuid import UUID

from pymysql.err import IntegrityError as MySQLIntegrityError

IST = timezone(timedelta(hours=5, minutes=30))
KEY_FORMAT = re.compile(r'[A-Za-z0-9_-]{43}')
PHONE = re.compile(r'[6-9][0-9]{9}')
TIMESTAMP = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}'
                       r'(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:?[0-5][0-9])')
UUID_FORMAT = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')
EMAIL_LOCAL = re.compile(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*")
EMAIL_LABEL = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?')
REQUIRED_TEXT = {'name': 120, 'course': 255, 'source': 120}
FIELDS = {*REQUIRED_TEXT, 'phone', 'email', 'message', 'enquiry_id', 'submitted_at'}


def init_sqlite_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS website_enquiry_api_keys (
        id INTEGER PRIMARY KEY, institute_id INTEGER NOT NULL, label TEXT NOT NULL,
        key_hash TEXT NOT NULL UNIQUE, is_active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL, revoked_at TEXT,
        FOREIGN KEY (institute_id) REFERENCES institutes(id)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS website_enquiries (
        id INTEGER PRIMARY KEY, institute_id INTEGER NOT NULL, enquiry_id TEXT NOT NULL,
        lead_id INTEGER, source TEXT NOT NULL, submitted_at TEXT NOT NULL, created_at TEXT NOT NULL,
        UNIQUE (institute_id, enquiry_id),
        FOREIGN KEY (institute_id) REFERENCES institutes(id),
        FOREIGN KEY (lead_id) REFERENCES leads(id) ON DELETE SET NULL
    )""")


def hash_key(key):
    return sha256(key.encode('ascii')).hexdigest()


def authenticate(conn, digest, *, lock=False):
    sql = """SELECT institute_id, key_hash, is_active, revoked_at
             FROM website_enquiry_api_keys WHERE key_hash=?"""
    if lock and hasattr(conn, '_conn'):
        sql += ' FOR SHARE'
    row = conn.execute(sql, (digest,)).fetchone()
    matches = compare_digest(digest, row['key_hash'] if row else '0' * 64)
    if matches and row and row['is_active'] == 1 and row['revoked_at'] is None:
        return row['institute_id']
    return None


def valid_text(value, limit, *, multiline=False):
    if not isinstance(value, str) or len(value) > limit:
        return False
    return all(
        (ord(char) >= 32 and ord(char) != 127 and not 0xD800 <= ord(char) <= 0xDFFF)
        or (multiline and char in '\r\n\t')
        for char in value
    )


def valid_email(value):
    if not isinstance(value, str) or len(value) > 254 or value.count('@') != 1:
        return False
    local, domain = value.split('@')
    labels = domain.split('.')
    return (len(local) <= 64 and EMAIL_LOCAL.fullmatch(local) and len(labels) >= 2
            and all(EMAIL_LABEL.fullmatch(label) for label in labels))


def validate(payload):
    """Return clean fields and errors whose contents are independent of supplied values."""
    if not isinstance(payload, dict):
        return {}, {'body': 'Expected a JSON object.'}
    errors, data = {}, {}
    # This one compatibility field is ignored even if provided. All other extra keys are rejected.
    if payload.keys() - FIELDS - {'institute_id'}:
        errors['body'] = 'Unknown field.'
    for field, limit in REQUIRED_TEXT.items():
        value = payload.get(field)
        if valid_text(value, limit) and value.strip():
            data[field] = value.strip()
        else:
            errors[field] = f'Use non-empty text up to {limit} characters.'

    phone = payload.get('phone')
    if isinstance(phone, str) and PHONE.fullmatch(phone):
        data['phone'] = phone
    else:
        errors['phone'] = 'Use a 10-digit Indian mobile number.'

    email = payload.get('email')
    if email is None or email == '':
        data['email'] = None
    elif valid_email(email):
        data['email'] = email
    else:
        errors['email'] = 'Use a valid email address.'

    message = payload.get('message', '')
    if valid_text(message, 4000, multiline=True):
        data['message'] = message
    else:
        errors['message'] = 'Use text up to 4000 characters.'

    enquiry_id = payload.get('enquiry_id')
    if isinstance(enquiry_id, str) and UUID_FORMAT.fullmatch(enquiry_id):
        data['enquiry_id'] = str(UUID(enquiry_id))
    else:
        errors['enquiry_id'] = 'Use a UUID.'

    submitted_at = payload.get('submitted_at')
    try:
        if not isinstance(submitted_at, str) or not TIMESTAMP.fullmatch(submitted_at):
            raise ValueError
        data['submitted_at'] = datetime.fromisoformat(submitted_at.replace('Z', '+00:00')).isoformat()
    except ValueError:
        errors['submitted_at'] = 'Use an ISO 8601 timestamp with a timezone.'
    return data, errors


def received(conn, institute_id, enquiry_id):
    return conn.execute(
        'SELECT 1 FROM website_enquiries WHERE institute_id=? AND enquiry_id=?',
        (institute_id, enquiry_id),
    ).fetchone() is not None


def receive(conn, digest, data):
    """Commit the lead and receipt together. Return the locked institute on creation."""
    # Authentication before validation used a read transaction on MySQL.
    conn.rollback()
    mysql = hasattr(conn, '_conn')
    conn.execute('START TRANSACTION' if mysql else 'BEGIN IMMEDIATE')
    institute_id = authenticate(conn, digest, lock=True)
    if institute_id is None:
        return 'unauthorized', None
    enquiry_id = data['enquiry_id']
    if received(conn, institute_id, enquiry_id):
        return 'already_received', None

    owner = conn.execute("""SELECT u.id
        FROM institute_memberships im
        JOIN users u ON u.id=im.user_id AND u.institute_id=im.institute_id
        WHERE im.institute_id=? AND im.membership_role='institute_admin'
          AND im.is_active=1 AND u.is_active=1
        ORDER BY u.id LIMIT 1""" + (' FOR SHARE' if mysql else ''), (institute_id,)).fetchone()
    if not owner:
        return 'unavailable', None

    phone = data['phone']
    prior_lead = conn.execute("""SELECT 1 FROM leads WHERE institute_id=?
        AND REPLACE(REPLACE(REPLACE(REPLACE(phone, ' ', ''), '-', ''), '(', ''), ')', '')
            IN (?, ?, ?, ?) LIMIT 1""", (institute_id, phone, '+91' + phone, '91' + phone, '0' + phone)).fetchone()

    now = datetime.now(IST)
    stamp = now.isoformat(timespec='seconds')
    notes = [f"Website page: {data['source']}", f"Submitted at: {data['submitted_at']}"]
    if prior_lead:
        notes.append('Repeat phone number: an earlier lead exists for this institute.')
    if data['message']:
        notes.extend(('', data['message']))
    lead_id = conn.execute("""INSERT INTO leads (
        institute_id, name, phone, email, interested_courses, lead_source, stage, status,
        next_followup_date, assigned_to_id, notes, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, 'Website', 'New Lead', 'active', ?, ?, ?, ?, ?)""",
        (institute_id, data['name'], phone, data['email'], data['course'],
         now.date().isoformat(), owner['id'], '\n'.join(notes), stamp, stamp)).lastrowid

    try:
        conn.execute("""INSERT INTO website_enquiries
            (institute_id, enquiry_id, lead_id, source, submitted_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?)""",
            (institute_id, enquiry_id, lead_id, data['source'], data['submitted_at'], stamp))
    except (sqlite3.IntegrityError, MySQLIntegrityError):
        conn.rollback()
        if received(conn, institute_id, enquiry_id):
            return 'already_received', None
        raise
    conn.commit()
    return 'created', institute_id
