"""Explicit operator entry point for the frozen production Branch 3 repair.

Run as python -m ops.repair_branch3_exam_production. Never imported by the web app.
"""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from hmac import compare_digest
import json
import os
from pathlib import Path
import re
import stat

from cryptography.fernet import Fernet, InvalidToken

from ops import repair_branch3_exam_institutes as local


INSTANCE = "global-it-edu-app:asia-south1:global-it-erp-production-db"
DATABASE = "global_it_erp_production"
SERVER_UUID = "edbda68e-900f-11f1-b71b-42010a400006"
ACK = "Institute 2 Branch 3: 60 applications, 53 attempts, institute_id only"
FREEZE_CHECKS = (
    "custom_domains_blocked", "direct_urls_blocked", "tagged_urls_blocked",
    "in_flight_requests_drained", "scheduled_and_manual_jobs_blocked",
    "running_jobs_drained", "repair_tables_trigger_free", "no_cascading_institute_references",
    "target_grants_and_lock_plans_verified", "backup_completed_and_recoverable",
)
COHORT = {"institute_id": 2, "branch_id": 3, "applications": 60, "attempts": 53}
MAX_WINDOW = timedelta(hours=1)
Refused = local.RepairRefused


def serialize(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=local._encode).encode()


def require_digest(content, expected, label):
    if not isinstance(expected, str) or not compare_digest(sha256(content).hexdigest(), expected):
        raise Refused(f"{label} SHA-256 does not match the operator's pin.")


def check_target(instance, database, server_uuid):
    if (instance, database, server_uuid) != (INSTANCE, DATABASE, SERVER_UUID):
        raise Refused("Project/region, instance, database or production server UUID differs from the approved target.")


def verify_evidence(path, digest, target, action, backup_id, manifest_digest, now):
    raw = path.read_bytes()
    require_digest(raw, digest, "Freeze and backup evidence")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise Refused("Freeze and backup evidence must be a JSON object.")
    expected = {"target": target, "action": action, "backup_id": backup_id,
                "manifest_sha256": manifest_digest, "cohort": COHORT}
    if any(data.get(key) != value for key, value in expected.items()):
        raise Refused("Freeze evidence does not match this operation, target, backup and cohort.")
    for field in ("ticket", "verified_by", "freeze_owner"):
        if not isinstance(data.get(field), str) or not data[field].strip():
            raise Refused("Freeze evidence needs a ticket, verifier and freeze owner.")
    if data["verified_by"].strip().casefold() == data["freeze_owner"].strip().casefold():
        raise Refused("A second operator must verify the freeze and drain.")
    checks = data.get("checks")
    if not isinstance(checks, dict) or any(checks.get(check) is not True for check in FREEZE_CHECKS):
        raise Refused("Freeze, drain, backup and database preflight checks must all be verified.")
    try:
        verified = datetime.fromisoformat(data["verified_at"])
        expires = datetime.fromisoformat(data["expires_at"])
        valid = verified <= now < expires <= verified + MAX_WINDOW
    except (KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        raise Refused("Freeze evidence is expired, future-dated or longer than one hour.")
    return expires


def private_backup(path):
    """Require an operator-owned private POSIX directory before opening any file."""
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
        raise Refused("Write operations require a POSIX operator host with owner-only storage.")
    repo = Path(__file__).resolve().parents[1]
    directory = path.parent.resolve(strict=True)
    actual = directory / path.name
    if actual.is_relative_to(repo) or directory.joinpath(".git").exists():
        raise Refused("Keep encrypted before-images outside Git.")
    for parent in directory.parents:
        if (parent / ".git").exists():
            raise Refused("Keep encrypted before-images outside Git.")
    info = directory.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise Refused("Before-image directory must be owned by the operator and private (0700).")
    return actual


def read_backup(path, cipher, expected_digest):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise Refused("Before-image must be an operator-owned private regular file.")
        content = handle.read()
    require_digest(content, expected_digest, "Encrypted before-image")
    try:
        return json.loads(cipher.decrypt(content), object_hook=local._decode)
    except (InvalidToken, ValueError) as exc:
        raise Refused("Before-image could not be authenticated and read.") from exc


def save_backup(path, cipher, payload):
    plaintext = serialize(payload)
    encrypted = cipher.encrypt(plaintext)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(encrypted)
        handle.flush()
        os.fsync(handle.fileno())
    directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
    digest = sha256(encrypted).hexdigest()
    if serialize(read_backup(path, cipher, digest)) != plaintext:
        raise Refused("Before-image readback differs from the locked rows.")
    return digest


def verify_write_schema(db):
    tables = db.rows("""SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES
        WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN
        ('lms_final_exam_applications','lms_final_exam_attempts',
         'lms_final_exam_staff_marks','certificates')""")
    if len(tables) != 4 or any(row["ENGINE"] != "InnoDB" for row in tables):
        raise Refused("Exam and dependency tables must all use InnoDB.")
    triggers = db.rows("""SELECT COUNT(*) AS present FROM information_schema.TRIGGERS
        WHERE TRIGGER_SCHEMA=DATABASE() AND EVENT_OBJECT_TABLE IN
        ('lms_final_exam_applications','lms_final_exam_attempts')""")
    if triggers[0]["present"]:
        raise Refused("Exam table triggers require review.")
    cascades = db.rows("""SELECT COUNT(*) AS present
        FROM information_schema.KEY_COLUMN_USAGE k
        JOIN information_schema.REFERENTIAL_CONSTRAINTS r
          ON r.CONSTRAINT_SCHEMA=k.CONSTRAINT_SCHEMA AND r.CONSTRAINT_NAME=k.CONSTRAINT_NAME
         AND r.TABLE_NAME=k.TABLE_NAME
        WHERE k.REFERENCED_TABLE_SCHEMA=DATABASE()
          AND k.REFERENCED_TABLE_NAME IN ('lms_final_exam_applications','lms_final_exam_attempts')
          AND k.REFERENCED_COLUMN_NAME='institute_id'
          AND r.UPDATE_RULE IN ('CASCADE','SET NULL','SET DEFAULT')""")
    if cascades[0]["present"]:
        raise Refused("Cascading institute references require review.")


def verify_dependency_plans(db, manifest, *, lock=False):
    # Include malformed institute stamps. Point lookups avoid a full index scan for
    # a large IN list, including on small or recently emptied dependency tables.
    lookups = []
    for table, column, ids in (
        ("lms_final_exam_staff_marks", "attempt_id", sorted(r["id"] for r in manifest["attempts"])),
        ("certificates", "student_id", sorted({r["student_id"] for r in manifest["applications"]})),
    ):
        indexes = db.rows(
            """SELECT INDEX_NAME FROM information_schema.STATISTICS
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s
                 AND COLUMN_NAME=%s AND SEQ_IN_INDEX=1 AND IS_VISIBLE='YES'
                 ORDER BY INDEX_NAME""",
            (table, column),
        )
        usable = [row["INDEX_NAME"] for row in indexes if re.fullmatch(r"[A-Za-z0-9_]+", row["INDEX_NAME"])]
        if not usable:
            raise Refused(f"Missing visible leading index for {table}.{column}; separately review schema.")
        index = usable[0]
        sql = f"SELECT 1 AS present FROM {table} FORCE INDEX (`{index}`) WHERE {column} = %s"
        plan = db.rows("EXPLAIN " + sql, (ids[0],), lock=lock)
        if len(plan) != 1 or plan[0]["key"] != index or plan[0]["type"] not in {"range", "ref", "const"}:
            raise Refused(f"Review a selective {table}.{column} lock plan before running writes.")
        lookups.append((sql, ids))
    return lookups


def require_no_locked_dependents(db, lookups):
    for sql, ids in lookups:
        for ident in ids:
            if db.rows(sql, (ident,), True):
                raise Refused("New associated marks or certificates require fresh review.")


def verify_stamps(db, before, stamp):
    for key, table in local.TABLES.items():
        rows = db.selected(table, [row["id"] for row in before[key]], True)
        expected = [dict(row, institute_id=stamp) for row in before[key]]
        if serialize(rows) != serialize(expected):
            raise Refused("A non-institute field or row order differs from the locked before-image.")


def transact(conn, manifest, target, action, *, path=None, cipher=None, backup_id=None,
             encrypted_digest=None, expires=None):
    """Use one fresh MySQL connection. The CLI verifies operator artifacts before connecting."""
    db = local.Database(conn)
    if db.sqlite or conn.server_status & 1:
        raise Refused("Use a fresh MySQL connection.")
    if action not in {"dry-run", "apply", "rollback"}:
        raise Refused("Unknown repair action.")
    write = action != "dry-run"
    if write and (not expires or datetime.now(timezone.utc) >= expires):
        raise Refused("Verified freeze must still be in effect.")
    try:
        db.execute("SET SESSION max_execution_time = 10000").close()
        db.execute("SET SESSION innodb_lock_wait_timeout = 10").close()
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ").close()
        if not write:
            db.execute("SET TRANSACTION READ ONLY").close()
        db.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT").close()
        identity = db.identity()
        if (identity.get("db"), identity.get("server_uuid")) != (target["database"], target["server_uuid"]):
            raise Refused("Connected database/server UUID differs from the approved target.")
        verify_write_schema(db)
        if not write:
            verify_dependency_plans(db, manifest)
        state, before = local._inspect(db, manifest, write, check_dependents=not write)
        if any(row["status"] != "APPROVED" for row in before["applications"]):
            raise Refused("Frozen applications no longer all have APPROVED status.")
        summary = dict(COHORT, state=state, changed_fields=0)
        if not write or (action == "apply" and state == "already_repaired"):
            conn.rollback()
            return summary
        lookups = verify_dependency_plans(db, manifest, lock=True)
        require_no_locked_dependents(db, lookups)
        metadata = {"version": 1, "target": target, "backup_id": backup_id,
                    "manifest_sha256": local.manifest_hash(manifest)}
        if action == "apply":
            digest = save_backup(path, cipher, dict(metadata, before=before))
            old, new = local.SOURCE, local.TARGET
        else:
            if state != "already_repaired":
                raise Refused("Inverse rollback requires all 113 stamps to be repaired.")
            payload = read_backup(path, cipher, encrypted_digest)
            if any(payload.get(key) != value for key, value in metadata.items()):
                raise Refused("Before-image belongs to another target, backup or manifest.")
            before = payload["before"]
            for key in local.TABLES:
                ids = [row["id"] for row in before[key]]
                if ids != sorted(row["id"] for row in manifest[key]) or any(
                    row["institute_id"] != local.SOURCE for row in before[key]
                ):
                    raise Refused("Before-image is outside the manifest or original stamp.")
            digest = encrypted_digest
            old, new = local.TARGET, local.SOURCE

        require_no_locked_dependents(db, lookups)
        verify_stamps(db, before, old)
        if datetime.now(timezone.utc) >= expires:
            raise Refused("Verified freeze window expired before updating stamps.")
        local._write_stamps(db, before, old, new)
        verify_stamps(db, before, new)
        state, _ = local._inspect(db, manifest, True, check_dependents=False)
        if state != ("already_repaired" if action == "apply" else "pending"):
            raise Refused("Final ownership or mismatch count did not match the requested operation.")
        require_no_locked_dependents(db, lookups)
        if datetime.now(timezone.utc) >= expires:
            raise Refused("Verified freeze window expired before commit.")
        conn.commit()
        return dict(summary, state=state, changed_fields=113, encrypted_backup_sha256=digest)
    except BaseException:
        conn.rollback()
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("instance", "database", "server-uuid", "manifest-sha256", "user"):
        parser.add_argument(f"--{field}", required=True)
    parser.add_argument("--ip-type", choices=("private", "public"), default="private",
                        help="Cloud SQL Connector IP type for the mTLS connection (default: private).")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--rollback", action="store_true")
    parser.add_argument("--ack")
    parser.add_argument("--backup-id")
    parser.add_argument("--encrypted-backup", type=Path)
    parser.add_argument("--encrypted-backup-sha256")
    parser.add_argument("--freeze-evidence", type=Path)
    parser.add_argument("--freeze-sha256")
    args = parser.parse_args(argv)

    try:
        check_target(args.instance, args.database, args.server_uuid)
        manifest = local.load_manifest()
        digest = local.manifest_hash(manifest)
        if not compare_digest(digest, args.manifest_sha256):
            raise Refused("Manifest SHA-256 differs from the approved manifest.")
        target = {"instance": args.instance, "database": args.database, "server_uuid": args.server_uuid}
        action = "apply" if args.apply else "rollback" if args.rollback else "dry-run"
        path = cipher = expires = None
        if action != "dry-run":
            if args.ack != f"{action}: {ACK}" or not re.fullmatch(r"[0-9]+", args.backup_id or ""):
                raise Refused("Exact write acknowledgment and successful Cloud SQL backup ID required.")
            if not (args.encrypted_backup and args.freeze_evidence and args.freeze_sha256):
                raise Refused("Encrypted before-image location and pinned freeze evidence required.")
            if args.rollback and not re.fullmatch(r"[0-9a-f]{64}", args.encrypted_backup_sha256 or ""):
                raise Refused("The encrypted before-image SHA-256 is required for rollback.")
            if args.encrypted_backup.suffix != ".fernet":
                raise Refused("Use a .fernet encrypted before-image path.")
            path = private_backup(args.encrypted_backup)
            expires = verify_evidence(args.freeze_evidence, args.freeze_sha256, target, action,
                                      args.backup_id, digest, datetime.now(timezone.utc))
            try:
                cipher = Fernet(os.environ["EXAM_REPAIR_BACKUP_KEY"].encode("ascii"))
            except (KeyError, ValueError) as exc:
                raise Refused("Load the independent backup encryption key into the operator process.") from exc
        password = os.environ.get("EXAM_REPAIR_MYSQL_PASSWORD")
        if not password:
            raise Refused("Load the least-privilege database credential into the operator process.")
    except Refused as exc:
        parser.exit(2, f"Repair refused: {exc}\n")
    except (OSError, ValueError, TypeError):
        parser.exit(2, "Repair refused: unreadable or invalid operator artifact.\n")

    from google.cloud.sql.connector import Connector, IPTypes
    from pymysql.cursors import DictCursor

    try:
        ip_type = IPTypes.PRIVATE if args.ip_type == "private" else IPTypes.PUBLIC
        with Connector(ip_type=ip_type, refresh_strategy="LAZY", timeout=15) as connector:
            with closing(connector.connect(args.instance, "pymysql", user=args.user, password=password,
                                           db=args.database, cursorclass=DictCursor, autocommit=False,
                                           read_timeout=20, write_timeout=20)) as conn:
                result = transact(conn, manifest, target, action, path=path, cipher=cipher,
                                  backup_id=args.backup_id, encrypted_digest=args.encrypted_backup_sha256,
                                  expires=expires)
    except Refused as exc:
        parser.exit(2, f"Repair refused: {exc}\n")
    except Exception:
        parser.exit(2, "Repair not confirmed. Keep the freeze and inspect the target read-only before retrying.\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
