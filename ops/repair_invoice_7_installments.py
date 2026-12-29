"""Guarded repair for a single installment schedule. Default mode is read-only."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from hmac import compare_digest
import json
import os
from pathlib import Path

from ops.repair_branch3_exam_production import (
    FREEZE_CHECKS, Refused, private_backup, read_backup, require_digest, save_backup, serialize,
)
from services import finance_ledger as ledger

INSTITUTE = 1
INVOICE = 7
ROW_IDS = (172, 173, 174)
BEFORE = (2200000, 600000, 600000)
AFTER = (1000000, 600000, 600000)
PAID = (1000000, 500000, 0)
BALANCES = (0, 100000, 600000)
STATUSES = ('paid', 'partially_paid', 'pending')
MANIFEST = dict(institute=INSTITUTE, invoice=INVOICE, invoice_no='GIT/B/257', total=2200000,
                row_ids=ROW_IDS, before=BEFORE, after=AFTER, paid=PAID, balances=BALANCES)
MANIFEST_DIGEST = sha256(serialize(MANIFEST)).hexdigest()


def snapshot(conn, lock=False):
    suffix = ' FOR UPDATE' if lock and hasattr(conn, '_conn') else ''
    invoice = conn.execute("""SELECT i.invoice_no, i.total_amount
        FROM invoices i JOIN students s ON i.student_id=s.id AND i.institute_id=s.institute_id
        WHERE i.id=? AND i.institute_id=?""" + suffix, (INVOICE, INSTITUTE)).fetchone()
    if (not invoice or invoice['invoice_no'] != MANIFEST['invoice_no']
            or ledger.paise(invoice['total_amount']) != MANIFEST['total']):
        raise Refused('Invoice identity or net total differs from the manifest.')
    rows = [dict(row) for row in conn.execute(
        'SELECT * FROM installment_plans WHERE invoice_id=? ORDER BY installment_no,id' + suffix,
        (INVOICE,),
    ).fetchall()]
    expected = tuple(enumerate(ROW_IDS, start=1))
    if tuple((row['installment_no'], row['id']) for row in rows) != expected:
        raise Refused('Installment IDs, numbering or row count differ from the manifest.')
    return rows


def protected_digest(conn):
    tables = ('invoices', 'receipts', 'finance_adjustments', 'bad_debt_writeoffs')
    rows = {}
    for table in tables:
        key = 'id' if table == 'invoices' else 'invoice_id'
        rows[table] = [dict(row) for row in conn.execute(
            f'SELECT * FROM {table} WHERE {key}=? AND institute_id=? ORDER BY id', (INVOICE, INSTITUTE)
        ).fetchall()]
    rows['receipt_details'] = [dict(row) for row in conn.execute(
        '''SELECT d.* FROM receipt_details d JOIN receipts r
           ON d.receipt_id=r.id AND d.institute_id=r.institute_id
           WHERE r.invoice_id=? AND r.institute_id=? ORDER BY d.receipt_id''', (INVOICE, INSTITUTE)
    ).fetchall()]
    return sha256(serialize(rows)).hexdigest()


def verify_balance(conn):
    if not ledger.available(conn):
        raise Refused('The reversal-aware finance ledger is required.')
    amounts = ledger.totals(conn, INSTITUTE, INVOICE)
    if tuple(amounts[key] for key in ('receipts', 'cash', 'charge', 'written_off', 'outstanding')) != (
        1500000, 1500000, 2200000, 0, 700000
    ) or amounts['invoice']['status'] == 'cancelled':
        raise Refused('Receipt, effective charge, write-off or outstanding totals have drifted.')


def verify_after(conn, rows):
    balance = ledger.installment_balance_sql(conn)
    collectible = conn.execute(f'''SELECT {balance} AS balance_due
        FROM installment_plans ip JOIN invoices i ON i.id=ip.invoice_id
        WHERE i.id=? AND i.institute_id=? ORDER BY ip.installment_no,ip.id''', (INVOICE, INSTITUTE)).fetchall()
    if (tuple(ledger.paise(row['amount_due']) for row in rows) != AFTER
            or tuple(ledger.paise(row['amount_paid']) for row in rows) != PAID
            or tuple(row['status'] for row in rows) != STATUSES
            or tuple(ledger.paise(row['balance_due']) for row in collectible) != BALANCES
            or rows[0]['remarks'] != 'Fully paid'):
        raise Refused('The repaired schedule, allocations, collectible balances or status do not match.')


def verify_write_schema(conn):
    tables = conn.execute("""SELECT ENGINE FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE()
        AND TABLE_NAME IN ('invoices','installment_plans','students','receipts','finance_adjustments',
                           'receipt_details','bad_debt_writeoffs')""").fetchall()
    if len(tables) != 7 or any(row['ENGINE'] != 'InnoDB' for row in tables):
        raise Refused('The repair requires all seven tables to use InnoDB.')
    index = conn.execute("""SELECT 1 FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE()
        AND TABLE_NAME='installment_plans' AND SEQ_IN_INDEX=1 AND COLUMN_NAME='invoice_id'
        AND IS_VISIBLE='YES'""").fetchone()
    if not index:
        raise Refused('Installment locking requires a visible invoice_id-leading index.')


def transact(conn, action='dry-run', *, target=None, save_before=None, saved=None, post_digest=None,
             backup_id=None, expires=None):
    """Run against a fresh connection. Write callers supply an authenticated backup."""
    mysql = hasattr(conn, '_conn')
    write = action in ('apply', 'rollback')
    if action not in ('apply', 'rollback', 'dry-run'):
        raise Refused('Unknown repair mode.')
    if (action == 'apply' and save_before is None) or (action == 'rollback' and not (saved and post_digest)):
        raise Refused('Write mode requires before-image protection.')
    try:
        if mysql:
            conn.execute('SET SESSION MAX_EXECUTION_TIME = 5000')
            conn.execute('SET SESSION innodb_lock_wait_timeout = 5')
            conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
            if not write:
                conn.execute('SET TRANSACTION READ ONLY')
        elif not write:
            conn.execute('PRAGMA query_only = ON')
        if mysql or write:
            ledger.begin(conn)
        else:
            conn.execute('BEGIN')
        if mysql:
            identity = conn.execute('SELECT DATABASE() AS db, @@server_uuid AS server_uuid').fetchone()
            if not target or (identity['db'], identity['server_uuid']) != (target['database'], target['server_uuid']):
                raise Refused('Database name or server UUID differs from the operator pin.')
            if write:
                verify_write_schema(conn)
        rows = snapshot(conn, lock=write)
        schedule = tuple(ledger.paise(row['amount_due']) for row in rows)
        verify_balance(conn)
        if schedule == AFTER:
            verify_after(conn, rows)
            if action != 'rollback':
                conn.rollback()
                return dict(state='already_repaired', collectible_paise=BALANCES)
        elif schedule != BEFORE or action == 'rollback':
            raise Refused('Installment amounts differ from the expected starting state.')
        elif rows[0]['remarks'] and not ledger.is_system_installment_remark(rows[0]['remarks']):
            raise Refused('Installment #1 has an operator remark that requires separate review.')

        if not write:
            conn.rollback()
            return dict(state='ready', scheduled_paise=BEFORE, projected_collectible_paise=BALANCES)

        protected = protected_digest(conn)
        stamp = dict(manifest_sha256=MANIFEST_DIGEST, target=target, protected_sha256=protected, backup_id=backup_id)
        if action == 'apply':
            backup_digest = save_before(dict(stamp, rows=rows))
            updated = conn.execute('''UPDATE installment_plans SET amount_due=?
                WHERE id=? AND invoice_id=? AND installment_no=1 AND amount_due=?''',
                (AFTER[0] / 100, ROW_IDS[0], INVOICE, BEFORE[0] / 100))
            if updated.rowcount != 1:
                raise Refused('Installment #1 no longer matches the amount guard.')
            ledger.sync_installments(conn, INSTITUTE, INVOICE, sync_invoice_status=False)
            conn.execute('UPDATE installment_plans SET remarks=? WHERE id=? AND invoice_id=?',
                         ('Fully paid', ROW_IDS[0], INVOICE))
            repaired = snapshot(conn)
            verify_after(conn, repaired)
            cache = {'amount_paid', 'status', 'remarks', 'updated_at'}
            for old, new in zip(rows, repaired, strict=True):
                changed = set(cache)
                if old['id'] == ROW_IDS[0]:
                    changed.add('amount_due')
                if any(old[key] != new[key] for key in old.keys() - changed):
                    raise Refused('An unrelated installment field changed.')
            result = dict(state='applied', collectible_paise=BALANCES, backup_sha256=backup_digest,
                          post_sha256=sha256(serialize(repaired)).hexdigest())
        else:
            require_digest(serialize(rows), post_digest, 'Current installment rows')
            if any(saved.get(key) != value for key, value in stamp.items()):
                raise Refused('Before-image belongs to another target or protected finance data has changed.')
            for row in saved['rows']:
                conn.execute('''UPDATE installment_plans SET amount_paid=?, status=?, remarks=?, updated_at=?
                    WHERE id=? AND invoice_id=?''',
                    (row['amount_paid'], row['status'], row['remarks'], row['updated_at'], row['id'], INVOICE))
            conn.execute('UPDATE installment_plans SET amount_due=? WHERE id=? AND invoice_id=?',
                         (BEFORE[0] / 100, ROW_IDS[0], INVOICE))
            if serialize(snapshot(conn)) != serialize(saved['rows']):
                raise Refused('Rollback rows differ from the authenticated before-image.')
            result = dict(state='rolled_back')
        if protected_digest(conn) != protected:
            raise Refused('A protected invoice, receipt, write-off or adjustment changed.')
        if expires is not None and datetime.now(timezone.utc) >= expires:
            raise Refused('The approved maintenance window expired.')
        conn.commit()
        return result
    except BaseException:
        conn.rollback()
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ('instance', 'database', 'server-uuid', 'manifest-sha256', 'user'):
        parser.add_argument(f'--{field}', required=True)
    parser.add_argument('--ip-type', choices=('private', 'public'), default='private',
                        help='Cloud SQL Connector IP type for the mTLS connection (default: private).')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--apply', action='store_true')
    modes.add_argument('--rollback', action='store_true')
    parser.add_argument('--ack')
    parser.add_argument('--backup-id')
    parser.add_argument('--before-image', type=Path)
    parser.add_argument('--backup-sha256')
    parser.add_argument('--post-sha256')
    parser.add_argument('--freeze-evidence', type=Path)
    parser.add_argument('--freeze-sha256')
    args = parser.parse_args(argv)
    action = 'apply' if args.apply else 'rollback' if args.rollback else 'dry-run'
    target = dict(instance=args.instance, database=args.database, server_uuid=args.server_uuid)

    try:
        if len(args.instance.split(':')) != 3 or not all(args.instance.split(':')):
            raise Refused('Use the full project:region:instance connection name.')
        if not compare_digest(args.manifest_sha256, MANIFEST_DIGEST):
            raise Refused('The manifest SHA-256 differs from the operator pin.')
        opts = dict(target=target)
        if action != 'dry-run':
            if args.ack != f'{action} invoice 7 GIT/B/257' or not args.backup_id:
                raise Refused('Exact action acknowledgment and an approved backup identity are required.')
            evidence = args.freeze_evidence.read_bytes()
            require_digest(evidence, args.freeze_sha256, 'Freeze and backup evidence')
            approval = json.loads(evidence)
            binding = dict(target=target, action=action, manifest_sha256=MANIFEST_DIGEST, backup_id=args.backup_id)
            verified = datetime.fromisoformat(approval['verified_at'])
            expires = datetime.fromisoformat(approval['expires_at'])
            if (any(approval.get(key) != value for key, value in binding.items())
                    or not datetime.now(timezone.utc) < expires <= verified + timedelta(hours=1)
                    or verified > datetime.now(timezone.utc)
                    or not all(approval['checks'].get(key) is True for key in FREEZE_CHECKS)
                    or not approval['ticket'] or not approval['verified_by'] or not approval['freeze_owner']
                    or approval['verified_by'].strip().casefold() == approval['freeze_owner'].strip().casefold()):
                raise Refused('Approval, target binding, freeze, drain or backup evidence is invalid.')

            from cryptography.fernet import Fernet

            path = private_backup(args.before_image)
            cipher = Fernet(os.environ['INSTALLMENT_REPAIR_BACKUP_KEY'])
            opts.update(backup_id=args.backup_id, expires=expires)
            if action == 'apply':
                opts['save_before'] = lambda before: save_backup(path, cipher, before)
            else:
                opts.update(saved=read_backup(path, cipher, args.backup_sha256), post_digest=args.post_sha256)

        from db import MySQLConnectionWrapper
        from google.cloud.sql.connector import Connector, IPTypes

        password = os.environ['INSTALLMENT_REPAIR_MYSQL_PASSWORD']
        ip_type = IPTypes.PRIVATE if args.ip_type == 'private' else IPTypes.PUBLIC
        with Connector(ip_type=ip_type, refresh_strategy='LAZY', timeout=15) as connector:
            with closing(connector.connect(args.instance, 'pymysql', user=args.user, password=password,
                                           db=args.database, autocommit=False, read_timeout=20,
                                           write_timeout=20)) as raw:
                result = transact(MySQLConnectionWrapper(raw), action, **opts)
    except Refused as exc:
        parser.exit(2, f'Repair refused: {exc}\n')
    except Exception:
        parser.exit(2, 'Repair outcome unconfirmed. Verify the pinned target read-only before retrying.\n')
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
