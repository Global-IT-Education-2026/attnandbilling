from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from unittest.mock import MagicMock, Mock

from cryptography.fernet import Fernet, InvalidToken
from google.cloud.sql import connector as cloud_sql
import pymysql
import pytest

from mysql_fixture import mysql_server  # noqa: F401 - fixture used by repair_db
from ops import repair_branch3_exam_production as prod
from test_branch3_exam_institute_repair import mutate, repair_db, snapshot  # noqa: F401


def cli_args():
    return [
        "--instance", prod.INSTANCE, "--database", prod.DATABASE,
        "--server-uuid", prod.SERVER_UUID, "--user", "test_reader",
        "--manifest-sha256", prod.local.manifest_hash(prod.local.load_manifest()),
    ]


@pytest.mark.parametrize(("ip_args", "expected"), [
    ([], cloud_sql.IPTypes.PRIVATE),
    (["--ip-type", "private"], cloud_sql.IPTypes.PRIVATE),
    (["--ip-type", "public"], cloud_sql.IPTypes.PUBLIC),
])
def test_cli_passes_ip_type_to_cloud_sql_connector(monkeypatch, ip_args, expected):
    connector_factory = MagicMock()
    connector = connector_factory.return_value.__enter__.return_value
    transact = Mock(return_value={"state": "pending", "changed_fields": 0})
    monkeypatch.setattr(cloud_sql, "Connector", connector_factory)
    monkeypatch.setattr(prod, "transact", transact)
    monkeypatch.setenv("EXAM_REPAIR_MYSQL_PASSWORD", "synthetic-test-only")

    prod.main(cli_args() + ip_args)

    connector_factory.assert_called_once_with(ip_type=expected, refresh_strategy="LAZY", timeout=15)
    assert connector.connect.call_args.args == (prod.INSTANCE, "pymysql")
    assert transact.call_args.args[2:] == (
        {"instance": prod.INSTANCE, "database": prod.DATABASE, "server_uuid": prod.SERVER_UUID},
        "dry-run",
    )
    connector.connect.return_value.close.assert_called_once_with()


def test_cli_rejects_unknown_ip_type_before_connecting(monkeypatch, capsys):
    connector_factory = Mock()
    monkeypatch.setattr(cloud_sql, "Connector", connector_factory)

    with pytest.raises(SystemExit, match="2"):
        prod.main(cli_args() + ["--ip-type", "other"])

    assert "invalid choice" in capsys.readouterr().err
    connector_factory.assert_not_called()


@pytest.mark.parametrize("index,value", [
    (1, "other:asia-south1:global-it-erp-production-db"),
    (1, "global-it-edu-app:asia-south1:other-instance"),
    (3, "erp_exam_repair_clone"),
    (5, "2fa94a9a-0000-4000-8000-000000000000"),
    (9, "0" * 64),
])
def test_wrong_target_or_manifest_is_refused_before_connect(index, value, capsys):
    args = cli_args()
    args[index] = value
    with pytest.raises(SystemExit, match="2"):
        prod.main(args)
    assert "Repair refused" in capsys.readouterr().err


@pytest.mark.parametrize("write_args,error", [
    (["--apply"], "acknowledgment"),
    (["--rollback", "--ack", f"apply: {prod.ACK}", "--backup-id", "123"], "acknowledgment"),
    (["--apply", "--ack", f"apply: {prod.ACK}", "--backup-id", "123"], "location"),
    (["--apply", "--ack", f"apply: {prod.ACK}", "--backup-id", "123",
      "--encrypted-backup", "rows.json", "--freeze-evidence", "freeze.json",
      "--freeze-sha256", "0" * 64], "encrypted before-image path"),
])
def test_write_options_fail_closed(write_args, error, capsys):
    with pytest.raises(SystemExit, match="2"):
        prod.main(cli_args() + write_args)
    assert error in capsys.readouterr().err


def evidence(now):
    return {
        "target": {"instance": prod.INSTANCE, "database": prod.DATABASE, "server_uuid": prod.SERVER_UUID},
        "manifest_sha256": "123", "action": "apply", "backup_id": "1234", "cohort": prod.COHORT.copy(),
        "ticket": "fixture", "verified_by": "reviewer", "freeze_owner": "operator",
        "verified_at": now.isoformat(), "expires_at": (now + timedelta(minutes=30)).isoformat(),
        "checks": dict.fromkeys(prod.FREEZE_CHECKS, True),
    }


@pytest.mark.parametrize("change", ["ok", "expired", "future", "overlong", "digest", "target",
                                    "operation", "in_flight", "manual_job", "same_operator", "same_operator_normalized"])
def test_freeze_requires_fresh_pinned_independent_drain_for_both_write_modes(tmp_path, change):
    now = datetime.now(timezone.utc)
    data = evidence(now)
    if change == "expired":
        data["expires_at"] = (now - timedelta(seconds=1)).isoformat()
    if change == "future":
        data["verified_at"] = (now + timedelta(seconds=1)).isoformat()
    if change == "overlong":
        data["expires_at"] = (now + timedelta(hours=2)).isoformat()
    if change == "target":
        data["target"]["server_uuid"] = "another"
    if change == "in_flight":
        data["checks"]["in_flight_requests_drained"] = False
    if change == "manual_job":
        data["checks"].pop("scheduled_and_manual_jobs_blocked")
    if change == "same_operator":
        data["verified_by"] = data["freeze_owner"]
    if change == "same_operator_normalized":
        data["verified_by"] = "  Straße "
        data["freeze_owner"] = "STRASSE"
    path = tmp_path / "freeze.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    digest = sha256(path.read_bytes()).hexdigest() if change != "digest" else "0" * 64
    target = evidence(now)["target"]
    if change == "ok":
        for action in ("apply", "rollback"):
            data["action"] = action
            path.write_text(json.dumps(data), encoding="utf-8")
            assert prod.verify_evidence(path, sha256(path.read_bytes()).hexdigest(),
                                        target, action, "1234", "123", now) > now
    else:
        with pytest.raises(prod.Refused):
            prod.verify_evidence(path, digest, target, "rollback" if change == "operation" else "apply",
                                 "1234", "123", now)


@pytest.mark.skipif(os.name != "posix", reason="Production before-image file checks require POSIX.")
def test_encrypted_file_round_trip_permissions_and_no_overwrite(tmp_path):
    path = prod.private_backup(tmp_path / "before.fernet")
    cipher = Fernet(Fernet.generate_key())
    payload = {"before": "synthetic answers"}
    digest = prod.save_backup(path, cipher, payload)
    assert prod.read_backup(path, cipher, digest) == payload
    assert b"synthetic answers" not in path.read_bytes()
    assert path.stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        prod.save_backup(path, cipher, payload)
    with pytest.raises(prod.Refused):
        prod.read_backup(path, Fernet(Fernet.generate_key()), digest)
    link = tmp_path / "link.fernet"
    link.symlink_to(path)
    with pytest.raises(OSError):
        prod.read_backup(link, cipher, digest)
    # A plaintext file with a valid checksum cannot be decrypted.
    path.write_bytes(prod.serialize(payload))
    with pytest.raises(prod.Refused):
        prod.read_backup(path, cipher, sha256(path.read_bytes()).hexdigest())


@pytest.fixture
def write_lab(repair_db, monkeypatch):
    with closing(repair_db()) as admin:
        db = prod.local.Database(admin)
        target = db.identity()
        target = {"instance": "disposable-fixture:test:local", "database": target["db"],
                  "server_uuid": target["server_uuid"]}
        db.execute("ALTER TABLE lms_final_exam_staff_marks ADD PRIMARY KEY (institute_id, attempt_id)").close()
        migration = Path(prod.__file__).resolve().parents[1] / "migrations/20261228_branch3_exam_repair_indexes.sql"
        sql = "\n".join(line for line in migration.read_text(encoding="utf-8").splitlines()
                        if not line.startswith("--"))
        for statement in sql.split(";"):
            if statement.strip():
                db.execute(statement).close()
        fixture_user = "test_" + target["database"]
        db.execute(f"CREATE USER '{fixture_user}'@'localhost' IDENTIFIED BY 'synthetic-test-only'").close()
        db.execute(f"GRANT SELECT ON `{target['database']}`.* TO '{fixture_user}'@'localhost'").close()
        for table in prod.local.TABLES.values():
            db.execute(f"GRANT UPDATE (institute_id) ON `{target['database']}`.`{table}` TO '{fixture_user}'@'localhost'").close()
        admin.commit()
        options = dict(host=admin.host, port=admin.port, user=fixture_user, password="synthetic-test-only",
                       database=target["database"], cursorclass=pymysql.cursors.DictCursor, autocommit=False)

    # Exercise the real authenticated ciphertext round trip even on Windows.
    # POSIX file ownership and durability checks have a separate test.
    backups = {}

    def save(path, cipher, payload):
        encrypted = cipher.encrypt(prod.serialize(payload))
        digest = sha256(encrypted).hexdigest()
        backups[path] = encrypted
        assert prod.serialize(read(path, cipher, digest)) == prod.serialize(payload)
        return digest

    def read(path, cipher, digest):
        prod.require_digest(backups[path], digest, "test before-image")
        try:
            return json.loads(cipher.decrypt(backups[path]), object_hook=prod.local._decode)
        except InvalidToken as exc:
            raise prod.Refused("invalid test ciphertext") from exc

    monkeypatch.setattr(prod, "save_backup", save)
    monkeypatch.setattr(prod, "read_backup", read)
    cipher = Fernet(Fernet.generate_key())

    def run(action, **kwargs):
        overrides = dict(path=Path("synthetic.fernet"), expires=datetime.now(timezone.utc) + timedelta(minutes=10),
                         cipher=cipher, backup_id="1234")
        overrides.update(kwargs)
        with closing(pymysql.connect(**options)) as conn:
            return prod.transact(conn, prod.local.load_manifest(), target, action, **overrides)

    yield run, options
    with closing(repair_db()) as admin:
        prod.local.Database(admin).execute(f"DROP USER '{fixture_user}'@'localhost'").close()
        admin.commit()


@pytest.mark.parametrize("repair_db", ["mysql"], indirect=True)
def test_apply_exact_fields_idempotency_and_inverse_with_minimum_grants(repair_db, write_lab):
    run, options = write_lab
    before = snapshot(repair_db)
    assert run("dry-run")["changed_fields"] == 0
    applied = run("apply")
    assert applied["changed_fields"] == 113
    after = snapshot(repair_db)
    manifest = prod.local.load_manifest()
    for key, table in prod.local.TABLES.items():
        ids = {row["id"] for row in manifest[key]}
        expected = [dict(row, institute_id=2) if row["id"] in ids else row for row in before[table]]
        assert prod.serialize(after[table]) == prod.serialize(expected)
    assert run("apply")["state"] == "already_repaired"
    assert run("rollback", encrypted_digest=applied["encrypted_backup_sha256"])["changed_fields"] == 113
    assert snapshot(repair_db) == before
    with closing(pymysql.connect(**options)) as conn, pytest.raises(pymysql.MySQLError, match="denied"):
        prod.local.Database(conn).execute("UPDATE lms_final_exam_attempts SET score_percent=0")


@pytest.mark.parametrize("repair_db", ["mysql"], indirect=True)
def test_dry_run_uses_server_enforced_read_only(repair_db, write_lab, monkeypatch):
    run, _ = write_lab
    def try_write(db, manifest, lock, **kwargs):
        db.execute("UPDATE lms_final_exam_attempts SET institute_id=2")
    monkeypatch.setattr(prod.local, "_inspect", try_write)
    with pytest.raises(pymysql.MySQLError) as exc:
        run("dry-run")
    assert exc.value.args[0] == 1792


@pytest.mark.parametrize("repair_db", ["mysql"], indirect=True)
@pytest.mark.parametrize(("defect", "error"), [
    ("index", "Missing visible leading index"),
    ("trigger", "Exam table triggers require review"),
    ("cascade", "Cascading institute references require review"),
])
def test_dry_run_refuses_schema_defects_before_freeze(repair_db, write_lab, defect, error):
    if defect == "index":
        mutate(repair_db, "DROP INDEX ix_exam_staff_marks_attempt_id ON lms_final_exam_staff_marks")
    elif defect == "trigger":
        mutate(repair_db, """CREATE TRIGGER exam_update BEFORE UPDATE ON lms_final_exam_attempts
            FOR EACH ROW SET NEW.score_percent = OLD.score_percent""")
    else:
        mutate(repair_db, "ALTER TABLE lms_final_exam_attempts ADD UNIQUE KEY stamp_ref (id,institute_id)")
        mutate(repair_db, """CREATE TABLE affected_child (attempt_id INT, institute_id INT,
            FOREIGN KEY (attempt_id,institute_id) REFERENCES lms_final_exam_attempts (id,institute_id)
            ON UPDATE CASCADE)""")
    before = snapshot(repair_db)
    # Use the lab inspection identity so trigger metadata is visible.
    with closing(repair_db()) as conn:
        identity = prod.local.Database(conn).identity()
        target = {"database": identity["db"], "server_uuid": identity["server_uuid"]}
        with pytest.raises(prod.Refused, match=error):
            prod.transact(conn, prod.local.load_manifest(), target, "dry-run")
    assert snapshot(repair_db) == before


@pytest.mark.parametrize("repair_db", ["mysql"], indirect=True)
@pytest.mark.parametrize("failure", ["mixed", "new_marks", "index", "cascade", "readback", "after_update", "inverse_drift", "expired"])
def test_refusal_or_atomic_rollback_leaves_rows_unchanged(repair_db, write_lab, monkeypatch, failure):
    run, _ = write_lab
    row = prod.local.load_manifest()["attempts"][0]
    if failure == "mixed":
        mutate(repair_db, "UPDATE lms_final_exam_attempts SET institute_id=2 WHERE id=%s", (row["id"],))
    if failure == "new_marks":
        mutate(repair_db, "INSERT INTO lms_final_exam_staff_marks VALUES (8,%s,12)", (row["id"],))
    if failure == "index":
        mutate(repair_db, "DROP INDEX ix_exam_staff_marks_attempt_id ON lms_final_exam_staff_marks")
    if failure == "cascade":
        mutate(repair_db, "ALTER TABLE lms_final_exam_attempts ADD UNIQUE KEY stamp_ref (id,institute_id)")
        mutate(repair_db, """CREATE TABLE affected_child (attempt_id INT, institute_id INT,
            FOREIGN KEY (attempt_id,institute_id) REFERENCES lms_final_exam_attempts (id,institute_id)
            ON UPDATE CASCADE)""")
    if failure == "readback":
        def unreadable(*args):
            raise prod.Refused("injected backup readback failure")
        monkeypatch.setattr(prod, "save_backup", unreadable)
    if failure == "after_update":
        def fail_after_apps(db, before, old, new):
            with db.execute("UPDATE lms_final_exam_applications SET institute_id=2 WHERE institute_id=1"):
                raise prod.Refused("injected attempt update failure")
        monkeypatch.setattr(prod.local, "_write_stamps", fail_after_apps)
    if failure == "inverse_drift":
        applied = run("apply")
        mutate(repair_db, "UPDATE lms_final_exam_attempts SET score_percent=1 WHERE id=%s", (row["id"],))
        before = snapshot(repair_db)
        with pytest.raises(prod.Refused):
            run("rollback", encrypted_digest=applied["encrypted_backup_sha256"])
    else:
        before = snapshot(repair_db)
        with pytest.raises(prod.Refused):
            run("apply", **({"expires": datetime.now(timezone.utc)} if failure == "expired" else {}))
    assert snapshot(repair_db) == before


@pytest.mark.parametrize("repair_db", ["mysql"], indirect=True)
def test_locked_dependency_ranges_block_concurrent_matching_inserts(repair_db, write_lab, monkeypatch):
    run, _ = write_lab
    insert = prod.local._write_stamps
    manifest = prod.local.load_manifest()

    def check_locked(db, before, old, new):
        with closing(repair_db()) as other:
            other_db = prod.local.Database(other)
            other_db.execute("SET SESSION innodb_lock_wait_timeout=1").close()
            for sql, ident in (
                ("INSERT INTO lms_final_exam_staff_marks VALUES (8,%s,20)", manifest["attempts"][0]["id"]),
                ("INSERT INTO certificates VALUES (1,%s,8)", manifest["applications"][0]["student_id"]),
            ):
                with pytest.raises(pymysql.MySQLError) as exc:
                    other_db.execute(sql, (ident,))
                assert exc.value.args[0] == 1205
                other.rollback()
        insert(db, before, old, new)

    monkeypatch.setattr(prod.local, "_write_stamps", check_locked)
    assert run("apply")["changed_fields"] == 113
