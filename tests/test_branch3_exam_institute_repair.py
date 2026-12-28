"""Atomic, exact-scope Branch 3 institute repair on disposable databases."""
from pathlib import Path
import json
import sqlite3
import uuid

import pymysql
import pytest

from mysql_fixture import mysql_server
from ops import repair_branch3_exam_institutes as fix


SCHEMA = """
CREATE TABLE institutes(id INTEGER PRIMARY KEY);
CREATE TABLE branches(id INTEGER PRIMARY KEY,institute_id INTEGER);
CREATE TABLE students(id INTEGER PRIMARY KEY,institute_id INTEGER,branch_id INTEGER);
CREATE TABLE courses(id INTEGER PRIMARY KEY,institute_id INTEGER);
CREATE TABLE lms_programs(id INTEGER PRIMARY KEY,institute_id INTEGER,course_id INTEGER);
CREATE TABLE lms_final_exam_applications(id INTEGER PRIMARY KEY,institute_id INTEGER,student_id INTEGER,course_id INTEGER,status VARCHAR(30),requested_exam_date VARCHAR(20),verified_name VARCHAR(50));
CREATE TABLE lms_final_exam_attempts(id INTEGER PRIMARY KEY,institute_id INTEGER,student_id INTEGER,course_id INTEGER,application_id INTEGER,score_percent DECIMAL(5,2),answers_json TEXT,submitted_at DATETIME);
CREATE TABLE lms_final_exam_staff_marks(institute_id INTEGER,attempt_id INTEGER,assignment_marks INTEGER);
CREATE TABLE certificates(id INTEGER PRIMARY KEY,student_id INTEGER,institute_id INTEGER);
INSERT INTO institutes VALUES(1),(2),(8);
INSERT INTO branches VALUES(3,2),(8,8);
INSERT INTO courses VALUES(1,2);
INSERT INTO lms_programs VALUES(26,2,1);
"""


@pytest.fixture(params=["sqlite", "mysql"])
def repair_db(request, tmp_path):
    mysql = request.param == "mysql"
    if mysql:
        options = dict(request.getfixturevalue("mysql_server"))
        admin = pymysql.connect(**options)
        name = "repair_" + uuid.uuid4().hex[:12]
        with admin.cursor() as cur:
            cur.execute("CREATE DATABASE " + name)
        admin.close()
        options.update(database=name, cursorclass=pymysql.cursors.DictCursor)
        def connect():
            return pymysql.connect(**options)
    else:
        path = tmp_path / "repair.db"
        def connect():
            conn = sqlite3.connect(path)
            conn.row_factory = sqlite3.Row
            return conn
    conn = connect()
    for sql in SCHEMA.split(";"):
        if sql.strip():
            conn.cursor().execute(sql)
    manifest = fix.load_manifest()
    db = fix.Database(conn)
    for ident in sorted({r["student_id"] for r in manifest["applications"]}):
        db.execute("INSERT INTO students VALUES(%s,2,3)", (ident,)).close()
    db.execute("INSERT INTO students VALUES(999999,8,8)").close()
    for row in manifest["applications"]:
        db.execute("INSERT INTO lms_final_exam_applications VALUES(%s,1,%s,%s,'APPROVED','2026-12-28','Synthetic student')",
                   (row["id"], row["student_id"], row["course_id"])).close()
    for row in manifest["attempts"]:
        db.execute("INSERT INTO lms_final_exam_attempts VALUES(%s,1,%s,%s,%s,42.50,%s,'2026-12-28 10:00:00')",
                   (row["id"], row["student_id"], row["course_id"], row["application_id"], '{"1":"answer"}')).close()
    # Outside the approved branch: even an inconsistent stamp must be untouched.
    db.execute("INSERT INTO lms_final_exam_applications VALUES(999999,1,999999,26,'PENDING','2027-01-01','Outside scope')").close()
    conn.commit()
    conn.close()
    yield connect
    if mysql:
        options.pop("database")
        admin = pymysql.connect(**options)
        with admin.cursor() as cur:
            cur.execute("DROP DATABASE " + name)
        admin.close()


def snapshot(connect):
    conn = connect()
    try:
        db = fix.Database(conn)
        return {table: db.rows("SELECT * FROM " + table + " ORDER BY id") for table in fix.TABLES.values()}
    finally:
        conn.close()


def mutate(connect, sql, args=()):
    conn = connect()
    try:
        fix.Database(conn).execute(sql, args).close()
        conn.commit()
    finally:
        conn.close()


def execute_repair(connect, **kwargs):
    conn = connect()
    try:
        return fix.repair(conn, **kwargs)
    finally:
        conn.close()


def test_dry_run_changes_nothing_and_writes_no_backup(repair_db, tmp_path):
    before = snapshot(repair_db)
    backup = tmp_path / "dry.json"
    result = execute_repair(repair_db, backup_path=backup)
    assert result["state"] == "pending" and result["changed_fields"] == 0
    assert snapshot(repair_db) == before and not backup.exists()


def test_exact_113_values_idempotency_and_guarded_rollback(repair_db, tmp_path):
    before = snapshot(repair_db)
    backup = tmp_path / "rollback.json"
    result = execute_repair(repair_db, apply=True, backup_path=backup)
    assert result["changed_fields"] == 113
    after = snapshot(repair_db)
    approved = fix.load_manifest()
    for key, table in fix.TABLES.items():
        ids = {r["id"] for r in approved[key]}
        assert after[table] == [dict(row, institute_id=2) if row["id"] in ids else row for row in before[table]]
    saved = backup.read_bytes()
    assert execute_repair(repair_db, apply=True, backup_path=backup)["state"] == "already_repaired"
    assert backup.read_bytes() == saved
    conn = repair_db()
    try:
        assert fix.rollback(conn, backup)["changed_fields"] == 113
    finally:
        conn.close()
    assert snapshot(repair_db) == before


@pytest.mark.parametrize("change,args", [
    ("DELETE FROM lms_final_exam_applications WHERE id=%s", "application"),
    ("UPDATE lms_final_exam_attempts SET institute_id=2 WHERE id=%s", "attempt"),
    ("UPDATE lms_final_exam_applications SET institute_id=NULL WHERE id=%s", "application"),
    ("UPDATE branches SET institute_id=8 WHERE id=3", None),
    ("UPDATE students SET branch_id=8 WHERE id=%s", "student"),
    ("UPDATE lms_programs SET institute_id=8 WHERE id=26", None),
    ("UPDATE courses SET institute_id=8 WHERE id=1", None),
    ("UPDATE lms_final_exam_attempts SET application_id=999999 WHERE id=%s", "attempt"),
    ("INSERT INTO lms_final_exam_staff_marks VALUES(2,%s,35)", "attempt"),
    ("INSERT INTO certificates VALUES(1,%s,2)", "student"),
    ("INSERT INTO lms_final_exam_applications VALUES(999998,1,%s,26,'PENDING','2027-01-01','New mismatch')", "student"),
])
def test_drift_refuses_all_writes(repair_db, tmp_path, change, args):
    m = fix.load_manifest()
    values = {"application": m["applications"][0]["id"], "attempt": m["attempts"][0]["id"],
              "student": m["applications"][0]["student_id"]}
    mutate(repair_db, change, (values[args],) if args else ())
    before = snapshot(repair_db)
    backup = tmp_path / "refused.json"
    with pytest.raises(fix.RepairRefused):
        execute_repair(repair_db, apply=True, backup_path=backup)
    assert snapshot(repair_db) == before and not backup.exists()


def test_attempt_sql_failure_rolls_back_all_prior_application_updates(repair_db, tmp_path):
    conn = repair_db()
    try:
        db = fix.Database(conn)
        if db.sqlite:
            db.execute("ALTER TABLE lms_final_exam_attempts ADD COLUMN must_keep_source INTEGER CHECK(institute_id=1)").close()
        else:
            db.execute("ALTER TABLE lms_final_exam_attempts ADD CONSTRAINT keep_source CHECK(institute_id=1)").close()
        conn.commit()
    finally:
        conn.close()
    before = snapshot(repair_db)
    with pytest.raises((sqlite3.IntegrityError, pymysql.MySQLError)):
        execute_repair(repair_db, apply=True, backup_path=tmp_path / "sql-failure.json")
    assert snapshot(repair_db) == before


def test_missing_or_existing_backup_refuses_before_updates(repair_db, tmp_path):
    before = snapshot(repair_db)
    with pytest.raises(fix.RepairRefused):
        execute_repair(repair_db, apply=True)
    existing = tmp_path / "existing.json"
    existing.write_text("keep")
    with pytest.raises(FileExistsError):
        execute_repair(repair_db, apply=True, backup_path=existing)
    assert existing.read_text() == "keep" and snapshot(repair_db) == before


def test_rollback_refuses_new_scores_and_retains_repaired_stamps(repair_db, tmp_path):
    backup = tmp_path / "before.json"
    execute_repair(repair_db, apply=True, backup_path=backup)
    attempt = fix.load_manifest()["attempts"][0]["id"]
    mutate(repair_db, "UPDATE lms_final_exam_attempts SET score_percent=99 WHERE id=%s", (attempt,))
    before = snapshot(repair_db)
    conn = repair_db()
    try:
        with pytest.raises(fix.RepairRefused):
            fix.rollback(conn, backup)
    finally:
        conn.close()
    assert snapshot(repair_db) == before


@pytest.mark.parametrize("host,database", [
    ("203.0.113.10", "erp_exam_repair_local"),
    ("127.0.0.1", "global_it_erp_production"),
    ("production.example", "global_it_erp_production"),
])
def test_cli_rejects_production_targets(host, database):
    with pytest.raises(fix.RepairRefused):
        fix.validate_local_target(host, database)

def test_repair_refuses_to_commit_or_rollback_callers_transaction(repair_db):
    conn = repair_db()
    try:
        db = fix.Database(conn)
        db.execute("UPDATE lms_final_exam_applications SET status='UNCOMMITTED' WHERE id=999999").close()
        with pytest.raises(fix.RepairRefused, match="fresh connection"):
            fix.repair(conn)
        assert db.rows("SELECT status FROM lms_final_exam_applications WHERE id=999999")[0]["status"] == "UNCOMMITTED"
        conn.rollback()
    finally:
        conn.close()


def test_rollback_rejects_backup_from_different_database_identity(repair_db, tmp_path):
    path = tmp_path / "backup.json"
    execute_repair(repair_db, apply=True, backup_path=path)
    data = json.loads(path.read_text())
    data["database_identity"] = {"engine": "mysql", "db": "other", "server_uuid": "other"}
    path.write_text(json.dumps(data))
    before = snapshot(repair_db)
    conn = repair_db()
    try:
        with pytest.raises(fix.RepairRefused, match="different database"):
            fix.rollback(conn, path)
    finally:
        conn.close()
    assert snapshot(repair_db) == before
