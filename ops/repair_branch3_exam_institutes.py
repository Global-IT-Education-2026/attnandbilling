"""Local-only, transactional repair of the approved Branch 3 exam institute stamps.

No application imports, dotenv loading, DDL, certificate generation or audit-table
writes. The default CLI operation is a dry run. Reviewed production execution is
deliberately outside this command's allowed targets.
"""
import argparse
import base64
import datetime as dt
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import sqlite3

MANIFEST = Path(__file__).with_name("data") / "branch3_exam_institute_repair.json"
TABLES = {
    "applications": "lms_final_exam_applications",
    "attempts": "lms_final_exam_attempts",
}
SOURCE, TARGET, BRANCH = 1, 2, 3


class RepairRefused(ValueError):
    """The current data no longer matches the approved scope."""


def load_manifest(path=MANIFEST):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if (data.get("source_institute_id"), data.get("target_institute_id"), data.get("branch_id")) != (SOURCE, TARGET, BRANCH):
        raise RepairRefused("Manifest ownership differs from the approved repair.")
    for key, count in (("applications", 60), ("attempts", 53)):
        rows = data.get(key, [])
        if len(rows) != count or len({r["id"] for r in rows}) != count:
            raise RepairRefused("Manifest must contain exactly 60 unique applications and 53 unique attempts.")
        if any(type(value) is not int or value < 1 for row in rows for value in row.values()):
            raise RepairRefused("Manifest identifiers must be positive integers.")
    apps = {row["id"]: row for row in data["applications"]}
    for row in data["attempts"]:
        parent = apps.get(row["application_id"])
        if not parent or any(row[field] != parent[field] for field in ("student_id", "course_id")):
            raise RepairRefused("Manifest attempt/application relationships disagree.")
    return data


def manifest_hash(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _encode(value):
    if isinstance(value, (dt.datetime, dt.date, dt.time, Decimal)):
        return {"_repair_type": type(value).__name__, "value": str(value)}
    if isinstance(value, bytes):
        return {"_repair_type": "bytes", "value": base64.b64encode(value).decode()}
    if isinstance(value, dt.timedelta):
        return {"_repair_type": "timedelta", "value": value.total_seconds()}
    raise TypeError("Unsupported backup value type: " + type(value).__name__)


def _decode(value):
    if set(value) != {"_repair_type", "value"}:
        return value
    kind, raw = value["_repair_type"], value["value"]
    convert = {"datetime": dt.datetime.fromisoformat, "date": dt.date.fromisoformat,
               "time": dt.time.fromisoformat, "Decimal": Decimal,
               "bytes": base64.b64decode, "timedelta": lambda x: dt.timedelta(seconds=x)}
    if kind not in convert:
        raise RepairRefused("Unsupported value type in backup.")
    return convert[kind](raw)


class Database:
    def __init__(self, conn):
        self.conn = conn
        self.sqlite = isinstance(conn, sqlite3.Connection)

    def execute(self, sql, params=()):
        cursor = self.conn.cursor()
        cursor.execute(sql.replace("%s", "?") if self.sqlite else sql, params)
        return cursor

    def rows(self, sql, params=(), lock=False):
        if lock and not self.sqlite:
            sql += " FOR UPDATE" if lock == "write" else " FOR SHARE"
        cursor = self.execute(sql, params)
        try:
            return [dict(row) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def begin(self, write):
        active = self.conn.in_transaction if self.sqlite else bool(self.conn.server_status & 1)
        if active:
            raise RepairRefused("Use a fresh connection; an existing transaction will not be committed.")
        if self.sqlite:
            self.execute("BEGIN IMMEDIATE" if write else "BEGIN").close()
        else:
            engine_rows = self.rows("""SELECT TABLE_NAME,ENGINE FROM information_schema.TABLES
                WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN
                ('lms_final_exam_applications','lms_final_exam_attempts')""")
            if len(engine_rows) != 2 or any(row["ENGINE"] != "InnoDB" for row in engine_rows):
                raise RepairRefused("Both repair tables must use transactional InnoDB storage.")
            self.conn.begin()

    def identity(self):
        if self.sqlite:
            rows = self.rows("PRAGMA database_list")
            return {"engine": "sqlite", "file": next(r["file"] for r in rows if r["name"] == "main")}
        return dict(self.rows("SELECT DATABASE() AS db,@@server_uuid AS server_uuid")[0], engine="mysql")

    def selected(self, table, ids, lock, columns="*"):
        slots = ",".join(["%s"] * len(ids))
        mode = "write" if lock and table in TABLES.values() else lock
        rows = self.rows("SELECT " + columns + " FROM " + table + " WHERE id IN (" + slots + ") ORDER BY id", ids, mode)
        if len(rows) != len(ids) or {r["id"] for r in rows} != set(ids):
            raise RepairRefused("A frozen record is missing or duplicated: " + table)
        return rows


def _inspect(db, manifest, lock, *, check_dependents=True):
    branch = db.rows("""SELECT b.id,b.institute_id FROM branches b
        JOIN institutes i ON i.id=b.institute_id WHERE b.id=%s""", (BRANCH,), lock)
    if len(branch) != 1 or branch[0]["institute_id"] != TARGET:
        raise RepairRefused("Branch 3 no longer belongs to Institute 2.")
    student_ids = sorted({r["student_id"] for r in manifest["applications"]})
    students = db.selected("students", student_ids, lock, "id,institute_id,branch_id")
    if any(s["institute_id"] != TARGET or s["branch_id"] != BRANCH for s in students):
        raise RepairRefused("An affected student is outside Institute 2 / Branch 3.")
    program_ids = sorted({r["course_id"] for r in manifest["applications"]})
    programs = db.selected("lms_programs", program_ids, lock, "id,institute_id,course_id")
    if any(p["institute_id"] != TARGET or not p["course_id"] for p in programs):
        raise RepairRefused("An affected exam program is not owned by Institute 2.")
    courses = db.selected("courses", sorted({p["course_id"] for p in programs}), lock, "id,institute_id")
    if any(c["institute_id"] != TARGET for c in courses):
        raise RepairRefused("A program's parent course is outside Institute 2.")
    current = {}
    for key, table in TABLES.items():
        rows = db.selected(table, [r["id"] for r in manifest[key]], lock)
        expected = {r["id"]: r for r in manifest[key]}
        for row in rows:
            if any(row.get(field) != value for field, value in expected[row["id"]].items()):
                raise RepairRefused("Frozen record parentage changed: " + table)
        current[key] = rows
    stamps = {r["institute_id"] for rows in current.values() for r in rows}
    if stamps == {SOURCE}:
        state = "pending"
    elif stamps == {TARGET}:
        state = "already_repaired"
    else:
        raise RepairRefused("Mixed, null or unexpected institute stamps; no partial repair is allowed.")
    for key, table in TABLES.items():
        bad = db.rows("SELECT e.id FROM " + table + """ e JOIN students s ON s.id=e.student_id
            WHERE s.institute_id=%s AND s.branch_id=%s
              AND (e.institute_id IS NULL OR e.institute_id<>s.institute_id) ORDER BY e.id""",
                      (TARGET, BRANCH), lock)
        expected_ids = {r["id"] for r in manifest[key]} if state == "pending" else set()
        if {r["id"] for r in bad} != expected_ids:
            raise RepairRefused("The branch mismatch set differs from the frozen approval.")
    if state == "pending" and check_dependents:
        _require_no_dependents(db, manifest, lock)
    return state, current


def _require_no_dependents(db, manifest, lock):
    attempt_ids = [r["id"] for r in manifest["attempts"]]
    student_ids = sorted({r["student_id"] for r in manifest["applications"]})
    for table, column, ids in [
        ("lms_final_exam_staff_marks", "attempt_id", attempt_ids),
        ("certificates", "student_id", student_ids),
    ]:
        if db.rows("SELECT 1 AS present FROM " + table + " WHERE " + column + " IN (" +
                   ",".join(["%s"] * len(ids)) + ")", ids, lock):
            raise RepairRefused("New associated marks/certificates require a fresh review.")


def _save_backup(path, manifest, before, identity):
    path = Path(path).resolve()
    repo = Path(__file__).resolve().parents[1]
    if path.is_relative_to(repo):
        raise RepairRefused("Store the private row backup outside the repository.")
    payload = {"version": 1, "manifest_sha256": manifest_hash(manifest),
               "created_at": dt.datetime.now(dt.timezone.utc).isoformat(), "database_identity": identity, "before": before}
    content = json.dumps(payload, default=_encode, sort_keys=True, indent=2).encode()
    # Refuse to overwrite an earlier rollback snapshot; write before any UPDATE.
    with path.open("xb") as handle:
        os.chmod(path, 0o600)
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    return hashlib.sha256(content).hexdigest()


def _write_stamps(db, before, old, new):
    for key, table in TABLES.items():
        for row in before[key]:
            cursor = db.execute("UPDATE " + table + " SET institute_id=%s WHERE id=%s AND institute_id=%s",
                                (new, row["id"], old))
            try:
                if cursor.rowcount != 1:
                    raise RepairRefused("A record changed while applying the repair.")
            finally:
                cursor.close()


def _verify_only_stamps(db, before, target):
    for key, table in TABLES.items():
        rows = db.selected(table, [r["id"] for r in before[key]], True)
        expected = {r["id"]: dict(r, institute_id=target) for r in before[key]}
        if {r["id"]: r for r in rows} != expected:
            raise RepairRefused("A value other than institute_id changed; transaction refused.")


def repair(conn, *, apply=False, backup_path=None):
    manifest = load_manifest()
    db = Database(conn)
    db.begin(apply)
    try:
        state, before = _inspect(db, manifest, apply)
        summary = {"state": state, "applications": 60, "attempts": 53,
                   "source_institute": SOURCE, "target_institute": TARGET, "branch_id": BRANCH}
        if state == "already_repaired" or not apply:
            conn.rollback()
            return dict(summary, applied=False, changed_fields=0)
        if backup_path is None:
            raise RepairRefused("An external private backup path is required before applying.")
        checksum = _save_backup(backup_path, manifest, before, db.identity())
        _write_stamps(db, before, SOURCE, TARGET)
        _verify_only_stamps(db, before, TARGET)
        # Recheck full approved ownership and absence of remaining branch mismatches.
        if _inspect(db, manifest, True)[0] != "already_repaired":
            raise RepairRefused("Post-repair ownership verification failed.")
        conn.commit()
        return dict(summary, state="repaired", applied=True, changed_fields=113,
                    backup_sha256=checksum)
    except BaseException:
        conn.rollback()
        raise


def rollback(conn, backup_path):
    manifest = load_manifest()
    payload = json.loads(Path(backup_path).read_text(encoding="utf-8"), object_hook=_decode)
    if payload.get("version") != 1 or payload.get("manifest_sha256") != manifest_hash(manifest):
        raise RepairRefused("Backup does not match this approved manifest.")
    before = payload["before"]
    for key in TABLES:
        if {r["id"] for r in before[key]} != {r["id"] for r in manifest[key]}:
            raise RepairRefused("Backup record IDs differ from the approval.")
        if any(r["institute_id"] != SOURCE for r in before[key]):
            raise RepairRefused("Backup is not the original Institute 1 state.")
    db = Database(conn)
    db.begin(True)
    try:
        if payload.get("database_identity") != db.identity():
            raise RepairRefused("Backup belongs to a different database/server.")
        if _inspect(db, manifest, True)[0] != "already_repaired":
            raise RepairRefused("Rollback requires a completely repaired state.")
        _require_no_dependents(db, manifest, True)
        _verify_only_stamps(db, before, TARGET)
        _write_stamps(db, before, TARGET, SOURCE)
        _verify_only_stamps(db, before, SOURCE)
        conn.commit()
        return {"state": "rolled_back", "changed_fields": 113}
    except BaseException:
        conn.rollback()
        raise


def validate_local_target(host, database):
    if host not in {"127.0.0.1", "localhost", "erp-pr14-db-20261228"}:
        raise RepairRefused("This CLI permits only the local test server.")
    if not database.startswith("erp_exam_repair_"):
        raise RepairRefused("This CLI permits only dedicated erp_exam_repair_ test schemas.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=3306)
    parser.add_argument("--database", required=True)
    parser.add_argument("--user", required=True)
    parser.add_argument("--expect-server-uuid")
    parser.add_argument("--backup")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--rollback", metavar="PRIVATE_BACKUP")
    args = parser.parse_args()
    validate_local_target(args.host, args.database)
    if (args.apply or args.rollback) and not args.expect_server_uuid:
        parser.error("A matching --expect-server-uuid is required for local writes.")
    password = os.environ.get("EXAM_REPAIR_MYSQL_PASSWORD")
    if not password:
        parser.error("Set EXAM_REPAIR_MYSQL_PASSWORD outside the repository.")
    import pymysql
    conn = pymysql.connect(host=args.host, port=args.port, database=args.database,
                           user=args.user, password=password, charset="utf8mb4",
                           cursorclass=pymysql.cursors.DictCursor, autocommit=False)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT DATABASE() AS db,@@server_uuid AS uuid")
            identity = cursor.fetchone()
        if identity["db"] != args.database or (args.expect_server_uuid and identity["uuid"] != args.expect_server_uuid):
            raise RepairRefused("Connected database/server identity differs from the requested target.")
        result = rollback(conn, args.rollback) if args.rollback else repair(
            conn, apply=args.apply, backup_path=args.backup)
        print(json.dumps(result, sort_keys=True))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
