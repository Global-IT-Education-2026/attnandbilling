"""Prepare an API key offline, optionally registering or rotating it in local SQLite."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat

from services.website_enquiries import hash_key, valid_text


def private_destination(path):
    if os.name != 'posix' or not hasattr(os, 'O_NOFOLLOW'):
        raise ValueError
    directory = path.parent.resolve(strict=True)
    repo = Path(__file__).resolve().parents[1]
    if directory.is_relative_to(repo) or any((parent / '.git').exists() for parent in (directory, *directory.parents)):
        raise ValueError
    info = directory.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError
    return directory / path.name


def write_handoff(path, handoff):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        json.dump(handoff, handle)
        handle.flush()
        os.fsync(handle.fileno())


def register_local(conn, handoff):
    institute = handoff['institute_id']
    created_at = handoff['created_at']
    conn.execute('BEGIN IMMEDIATE')
    if not conn.execute('SELECT 1 FROM institutes WHERE id=?', (institute,)).fetchone():
        raise ValueError
    old_id = handoff['replaces_key_id']
    if old_id is not None:
        revoked = conn.execute("""UPDATE website_enquiry_api_keys SET is_active=0, revoked_at=?
            WHERE id=? AND institute_id=? AND is_active=1 AND revoked_at IS NULL""",
            (created_at, old_id, institute))
        if revoked.rowcount != 1:
            raise ValueError
    conn.execute("""INSERT INTO website_enquiry_api_keys (institute_id, label, key_hash, created_at)
        VALUES (?, ?, ?, ?)""", (institute, handoff['label'], handoff['key_hash'], created_at))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--institute-id', type=int, required=True)
    parser.add_argument('--label', required=True, help='Non-personal key label')
    parser.add_argument('--out', type=Path, required=True, help='New file in a private POSIX directory outside Git')
    parser.add_argument('--rotate-key-id', type=int, help='Active key ID to revoke for the same institute')
    parser.add_argument('--sqlite', type=Path, help='Existing local SQLite database')
    args = parser.parse_args(argv)
    try:
        label = args.label.strip()
        if args.institute_id <= 0 or (args.rotate_key_id is not None and args.rotate_key_id <= 0):
            raise ValueError
        if not label or not valid_text(label, 120):
            raise ValueError
        path = private_destination(args.out)
        key = secrets.token_urlsafe(32)
        handoff = dict(institute_id=args.institute_id, label=label, key=key, key_hash=hash_key(key),
                       replaces_key_id=args.rotate_key_id, created_at=datetime.now(timezone.utc).isoformat(timespec='seconds'))
        if args.sqlite is None:
            write_handoff(path, handoff)
        else:
            database = args.sqlite.resolve(strict=True).as_uri()
            with closing(sqlite3.connect(database + '?mode=rw', uri=True)) as conn, conn:
                conn.execute('PRAGMA foreign_keys=ON')
                register_local(conn, handoff)
                write_handoff(path, handoff)
    except (OSError, sqlite3.Error, ValueError):
        parser.exit(2, 'Key preparation failed. Check the local target and private output before retrying.\n')
    print('Key handoff prepared in the private output file.')


if __name__ == '__main__':
    main()
