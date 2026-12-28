from contextlib import closing
import sqlite3

import pytest
from flask import Flask, jsonify
from flask_wtf import CSRFProtect
from flask_wtf.csrf import generate_csrf

from modules.core import routes as core
from modules.leads import routes as leads
from modules.leads.services import followup_reminder_counts
from modules.reports import routes as reports
from services import tenant_context


@pytest.fixture
def crm_web(tmp_path, monkeypatch):
    path = tmp_path / "crm.db"

    def connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        conn.create_function("parse_date", 1, lambda value: value)
        return conn

    with closing(connect()) as conn:
        conn.executescript("""
            CREATE TABLE users (id INTEGER, institute_id INTEGER, role TEXT, is_active INTEGER,
                branch_id INTEGER, can_view_all_branches INTEGER, full_name TEXT, username TEXT);
            CREATE TABLE institute_memberships (user_id INTEGER, institute_id INTEGER,
                membership_role TEXT, is_active INTEGER);
            CREATE TABLE branches (id INTEGER, institute_id INTEGER, is_active INTEGER,
                branch_name TEXT, branch_code TEXT);
            CREATE TABLE courses (id INTEGER, institute_id INTEGER, is_active INTEGER, course_name TEXT);
            CREATE TABLE leads (id INTEGER PRIMARY KEY, institute_id INTEGER, branch_id INTEGER,
                assigned_to_id INTEGER, name TEXT, phone TEXT, whatsapp TEXT, is_deleted INTEGER, status TEXT,
                stage TEXT, next_followup_date TEXT, last_contact_date TEXT, followup_count INTEGER, updated_at TEXT);
            CREATE TABLE followups (id INTEGER PRIMARY KEY, institute_id INTEGER DEFAULT 1,
                lead_id INTEGER, user_id INTEGER, method TEXT, outcome TEXT, note TEXT,
                next_followup_date TEXT, created_at TEXT);
            CREATE TABLE students (id INTEGER, institute_id INTEGER);
            CREATE TABLE batches (id INTEGER, institute_id INTEGER, branch_id INTEGER);
            CREATE TABLE attendance_records (id INTEGER, student_id INTEGER, batch_id INTEGER, branch_id INTEGER);
            INSERT INTO users VALUES (10,2,'admin',1,3,1,'Own admin','admin2'),
                (11,2,'staff',1,3,1,'Own staff','staff2'), (20,1,'admin',1,8,1,'Foreign admin','admin1');
            INSERT INTO institute_memberships VALUES (10,2,'institute_admin',1),
                (11,2,'staff',1), (20,1,'institute_admin',1);
            INSERT INTO branches VALUES (3,2,1,'Own branch','B3'),(8,1,1,'Foreign branch','B8');
            INSERT INTO courses VALUES (3,2,1,'Own course'),(8,1,1,'Foreign course'),(9,2,0,'Inactive');
            INSERT INTO leads VALUES
                (1,2,3,11,'Own lead','111','111',0,'active','New Lead','2026-12-27',NULL,0,NULL),
                (2,1,8,20,'Foreign lead','222','222',0,'active','New Lead','2026-12-28',NULL,0,NULL),
                (3,1,8,20,'Foreign deleted','333','333',1,'active','New Lead','2026-12-28',NULL,0,NULL),
                (4,2,3,10,'Own deleted','444','444',1,'active','New Lead','2026-12-27',NULL,0,NULL),
                (5,2,3,10,'Admin lead','555','555',0,'active','Contacted','2026-12-28',NULL,0,NULL);
            INSERT INTO branches VALUES (7,2,0,'Inactive branch','B7');
            INSERT INTO students VALUES (1,2),(2,1);
            INSERT INTO batches VALUES (1,2,3),(2,1,8),(3,1,3);
            INSERT INTO attendance_records VALUES (1,1,1,3),(2,2,2,8),(3,2,1,3),(4,1,2,8),(5,1,3,3);
        """)

    app = Flask(__name__)
    app.secret_key = "synthetic-crm-testing-only"
    CSRFProtect(app)
    tenant = tenant_context.TenantContext(2, "Test institute", "Test", "test", "active",
                                          "Asia/Kolkata", "en", "INR", "localhost", "domain")
    monkeypatch.setattr(tenant_context, "get_current_tenant", lambda: tenant)
    for module in (leads, reports, core):
        monkeypatch.setattr(module, "get_conn", connect)
    monkeypatch.setattr(leads, "log_activity", lambda **kwargs: None)
    monkeypatch.setattr(leads, "render_template", lambda name, **context: jsonify({
        "courses": [row["course_name"] for row in context.get("active_courses", [])],
        "leads": [row["name"] for row in context.get("leads", [])],
    }))
    monkeypatch.setattr(reports, "render_template", lambda name, **context: jsonify(context["stats"]))
    app.register_blueprint(core.core_bp)
    app.register_blueprint(leads.leads_bp, url_prefix="/leads")
    app.register_blueprint(reports.reports_bp, url_prefix="/reports")

    @app.get("/test-token")
    def csrf_token():
        return generate_csrf()

    client = app.test_client()
    with client.session_transaction() as state:
        state.update(user_id=10, institute_id=2, role="admin", branch_id=3)
    token = client.get("/test-token").text
    return client, connect, token


@pytest.mark.parametrize("path", ["/leads/2", "/leads/2/edit", "/leads/2/followups/new",
                                  "/leads/2/delete", "/leads/3/restore", "/leads/2/mark-lost",
                                  "/leads/2/stage", "/leads/2/reassign", "/leads/2/ai-assist"])
def test_crafted_foreign_ids_are_denied_without_mutation(crm_web, path):
    client, connect, token = crm_web
    if path.endswith(("/edit", "/2")):
        response = client.get(path)
    else:
        response = client.post(path, data={"csrf_token": token})
    assert response.status_code in {302, 404}
    assert b"Foreign lead" not in response.data
    with closing(connect()) as conn:
        assert [tuple(row) for row in conn.execute("SELECT id, is_deleted FROM leads WHERE institute_id=1")] == [
            (2, 0), (3, 1)
        ]
        assert conn.execute("SELECT COUNT(*) FROM followups").fetchone()[0] == 0


def test_deleted_leads_and_course_choices_are_institute_scoped(crm_web):
    client, _, _ = crm_web
    assert client.get("/leads/deleted").json["leads"] == ["Own deleted"]
    for path in ("/leads/new", "/leads/1/edit"):
        assert client.get(path).json["courses"] == ["Own course"]


@pytest.mark.parametrize("branch", [8, 7, "not-an-id"])
def test_create_and_edit_refuse_foreign_inactive_or_malformed_branch(crm_web, branch):
    client, _, token = crm_web
    for path in ("/leads/new", "/leads/1/edit"):
        assert client.post(path, data={"csrf_token": token, "branch_id": branch}).status_code == 400


def test_followup_persists_institute_and_keeps_csrf(crm_web):
    client, connect, token = crm_web
    assert client.post("/leads/1/followups/new").status_code == 400
    response = client.post("/leads/1/followups/new", data={"csrf_token": token, "note": "Synthetic follow-up"})
    assert response.status_code == 302
    with closing(connect()) as conn:
        assert tuple(conn.execute("SELECT institute_id,lead_id,note FROM followups").fetchone()) == (
            2, 1, "Synthetic follow-up"
        )
        assert conn.execute("SELECT followup_count FROM leads WHERE id=1").fetchone()[0] == 1


@pytest.mark.parametrize("session_change", [{"role": "staff"}, {"support_session_id": 1}, {"institute_id": 1}])
def test_crm_rejects_stale_role_support_and_wrong_tenant(crm_web, session_change):
    client, _, _ = crm_web
    with client.session_transaction() as state:
        state.update(session_change)
    assert client.get("/leads/new").status_code == 403


def test_reminders_match_tenant_and_assignment_even_for_all_branch_staff(crm_web):
    _, connect, _ = crm_web
    with closing(connect()) as conn:
        assert followup_reminder_counts(conn, 2, {"role": "admin", "id": 10}, "2026-12-28") == {
            "due_today": 1, "overdue": 1
        }
        assert followup_reminder_counts(conn, 2, {"role": "staff", "id": 11}, "2026-12-28") == {
            "due_today": 0, "overdue": 1
        }


def test_attendance_overview_requires_agreeing_student_branch_and_batch_ownership(crm_web):
    client, _, _ = crm_web
    response = client.get("/reports/")
    assert response.status_code == 200
    assert response.json["attendance_records"]["count"] == 1
    with client.session_transaction() as state:
        state.update(user_id=11, role="staff")
    assert client.get("/reports/").status_code == 302
