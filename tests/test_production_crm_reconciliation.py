from contextlib import closing
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit
import json
import sqlite3

import pytest
from flask import Flask, jsonify
from flask_wtf import CSRFProtect
from flask_wtf.csrf import generate_csrf

from modules.core import routes as core
from modules.leads import routes as leads, services as lead_services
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
                stage TEXT, next_followup_date TEXT, last_contact_date TEXT, followup_count INTEGER, updated_at TEXT,
                lost_reason TEXT, gender TEXT, age INTEGER, education_status TEXT, stream TEXT,
                institute_name TEXT, career_goal TEXT,
                interested_courses TEXT, lead_source TEXT, decision_maker TEXT, parent_discussion_status TEXT,
                visit_status TEXT, lead_location TEXT, start_timeframe TEXT, lead_score INTEGER, notes TEXT,
                created_at TEXT, conversion_date TEXT);
            CREATE TABLE followups (id INTEGER PRIMARY KEY, institute_id INTEGER DEFAULT 1,
                lead_id INTEGER, user_id INTEGER, method TEXT, outcome TEXT, note TEXT,
                next_followup_date TEXT, created_at TEXT);
            CREATE TABLE activity_logs (id INTEGER PRIMARY KEY, institute_id INTEGER, user_id INTEGER,
                branch_id INTEGER, action_type TEXT, module_name TEXT, record_id INTEGER,
                description TEXT, created_at TEXT);
            CREATE TABLE students (id INTEGER, institute_id INTEGER);
            CREATE TABLE batches (id INTEGER, institute_id INTEGER, branch_id INTEGER);
            CREATE TABLE attendance_records (id INTEGER, student_id INTEGER, batch_id INTEGER, branch_id INTEGER);
            INSERT INTO users VALUES (10,2,'admin',1,3,1,'Own admin','admin2'),
                (11,2,'staff',1,3,1,'Own staff','staff2'), (20,1,'admin',1,8,1,'Foreign admin','admin1');
            INSERT INTO institute_memberships VALUES (10,2,'institute_admin',1),
                (11,2,'staff',1), (20,1,'institute_admin',1);
            INSERT INTO branches VALUES (3,2,1,'Own branch','B3'),(8,1,1,'Foreign branch','B8');
            INSERT INTO courses VALUES (3,2,1,'Own course'),(8,1,1,'Foreign course'),(9,2,0,'Inactive');
            INSERT INTO leads (id, institute_id, branch_id, assigned_to_id, name, phone, whatsapp,
                is_deleted, status, stage, next_followup_date, last_contact_date, followup_count, updated_at) VALUES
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
    monkeypatch.setattr(lead_services, "get_current_tenant", lambda: tenant)
    for module in (leads, reports, core):
        monkeypatch.setattr(module, "get_conn", connect)
    monkeypatch.setattr(leads, "log_activity", lambda **kwargs: None)
    monkeypatch.setattr(leads, "render_template", lambda name, **context: jsonify({
        "courses": [row["course_name"] for row in context.get("active_courses", [])],
        "leads": [row["name"] for row in context.get("leads", [])],
        "accountability": context.get("accountability"),
        "exceptions": [row["label"] for row in context.get("exceptions", [])],
        "slot_options": bool(context.get("followup_slots")),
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
    response = client.post("/leads/1/followups/new", data={
        "csrf_token": token, "note": "Synthetic follow-up", "next_followup_date": "2030-01-02",
    })
    assert response.status_code == 302
    with closing(connect()) as conn:
        assert tuple(conn.execute("SELECT institute_id,lead_id,note FROM followups").fetchone()) == (
            2, 1, "Synthetic follow-up"
        )
        assert tuple(conn.execute("SELECT stage, next_followup_date, followup_count FROM leads WHERE id = 1").fetchone()) == (
            "Contacted", "2030-01-02", 1,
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


@pytest.fixture
def capture_fields():
    # Reserved-style synthetic fixtures, with no names or contact details from production.
    return {"name": "Fixture 01", "phone": "9000000000", "interested_courses": "Own course",
            "lead_source": "Referral"}


def test_quick_capture_sets_ist_defaults_and_branch(crm_web, capture_fields, monkeypatch):
    client, connect, token = crm_web
    with closing(connect()) as conn:
        conn.execute("UPDATE users SET can_view_all_branches = 0 WHERE id = 11")
        conn.commit()
    with client.session_transaction() as state:
        state.update(user_id=11, role="staff")

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            utc = datetime.fromisoformat("2026-12-31T20:00:00+00:00")
            return utc.astimezone(tz) if tz else utc.replace(tzinfo=None)

    monkeypatch.setattr(leads, "datetime", FixedDateTime)

    response = client.post("/leads/new", data={"csrf_token": token, **capture_fields})
    assert response.status_code == 302
    with closing(connect()) as conn:
        row = conn.execute("SELECT * FROM leads WHERE name = ?", (capture_fields["name"],)).fetchone()
        assert row["branch_id"] == 3 and row["institute_id"] == 2
        assert row["whatsapp"] == row["phone"] == capture_fields["phone"]
        assert row["last_contact_date"] == row["next_followup_date"] == "2027-01-01"
        assert (row["stage"], row["decision_maker"], row["parent_discussion_status"], row["visit_status"]) == (
            "New Lead", "Self", "Pending", "Not Visited",
        )
        assert row["gender"] is row["age"] is row["education_status"] is row["career_goal"] is None
        assert row["lead_score"] == lead_services.compute_lead_score({"lead_source": "Referral"}) == 25


@pytest.mark.parametrize("missing", ["name", "phone", "interested_courses", "lead_source"])
def test_quick_capture_requires_each_core_field(crm_web, capture_fields, missing):
    client, connect, token = crm_web
    del capture_fields[missing]
    response = client.post("/leads/new", data={"csrf_token": token, **capture_fields})
    assert response.status_code == 200
    with closing(connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 5


def test_capture_course_choices_are_institute_scoped(crm_web, capture_fields):
    client, connect, token = crm_web
    response = client.post("/leads/new", data={
        "csrf_token": token, **capture_fields, "interested_courses": "Foreign course",
    })
    assert response.status_code == 200
    with closing(connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 5


@pytest.mark.parametrize("whatsapp", ["", "8000000000"])
def test_quick_capture_keeps_whatsapp_override(crm_web, capture_fields, whatsapp):
    client, connect, token = crm_web
    response = client.post("/leads/new", data={
        "csrf_token": token, **capture_fields, "same_as_phone": "0", "whatsapp": whatsapp,
    })
    assert response.status_code == 302
    with closing(connect()) as conn:
        row = conn.execute("SELECT whatsapp FROM leads WHERE name = ?", (capture_fields["name"],)).fetchone()
        assert row["whatsapp"] == (whatsapp or None)


def test_edit_accepts_blank_optional_values(crm_web, capture_fields):
    client, connect, token = crm_web
    response = client.post("/leads/new", data={"csrf_token": token, **capture_fields, "notes": "Fixture notes"})
    assert response.status_code == 302
    with closing(connect()) as conn:
        lead_id = conn.execute("SELECT MAX(id) FROM leads").fetchone()[0]
    response = client.post(f"/leads/{lead_id}/edit", data={
        "csrf_token": token, **capture_fields, "whatsapp": "", "age": "", "notes": "Fixture notes",
    })
    assert response.status_code == 302
    with closing(connect()) as conn:
        row = conn.execute("SELECT whatsapp, age, notes, lead_score FROM leads WHERE id = ?", (lead_id,)).fetchone()
        assert tuple(row) == (None, None, "Fixture notes", 25)


@pytest.mark.parametrize("number", ["9000000000", "+919000000000", "919000000000",
                                    "09000000000", "+91 90000-00000"])
def test_whatsapp_normalizes_and_uses_tenant_brand(crm_web, number):
    lead = {"whatsapp": number, "phone": "8000000000", "stage": "New Lead",
            "interested_courses": "Course & Practice"}
    url = lead_services.whatsapp_link(lead)
    parts = urlsplit(url)
    assert (parts.scheme, parts.netloc, parts.path) == ("https", "wa.me", "/919000000000")
    assert "%26" in parts.query
    assert parse_qs(parts.query)["text"] == ["Hi! This is Test. Thanks for your interest in Course & Practice. How can we help?"]


@pytest.mark.parametrize("number", ["", "001", "1234567890", "12345678901234"])
def test_whatsapp_invalid_numbers_omit_link(crm_web, number):
    assert lead_services.whatsapp_link({"phone": number}) == ""


def test_whatsapp_uses_phone_and_request_tenant(crm_web, monkeypatch):
    monkeypatch.setattr(lead_services, "get_current_tenant", lambda: type("Tenant", (), {"short_name": "Tenant B"})())
    url = lead_services.whatsapp_link({"phone": "8000000000", "stage": "Visit Scheduled"})
    assert url.startswith("https://wa.me/918000000000?")
    message, = parse_qs(urlsplit(url).query)["text"]
    assert "Tenant B" in message and "confirming your visit" in message


@pytest.mark.parametrize("path", ["/leads/followups/complete", "/leads/1/followups/new"])
@pytest.mark.parametrize("date_value", ["", "2030-02-30"])
def test_active_followup_requires_valid_date_without_mutation(crm_web, path, date_value):
    client, connect, token = crm_web
    response = client.post(path, data={
        "csrf_token": token, "lead_id": 1, "stage": "Interested", "next_followup_date": date_value,
    })
    assert response.status_code == 302
    with client.session_transaction() as state:
        assert ("danger", "Enter a valid next follow-up date for an active lead.") in state["_flashes"]
    with closing(connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM followups").fetchone()[0] == 0
        assert tuple(conn.execute("SELECT stage, next_followup_date, followup_count FROM leads WHERE id = 1").fetchone()) == (
            "New Lead", "2026-12-27", 0,
        )


@pytest.mark.parametrize("stage", ["Interested", "Visit Scheduled", "Demo", "Converted", "Lost"])
def test_quick_complete_accepts_only_active_stages(crm_web, stage):
    client, connect, token = crm_web
    response = client.post("/leads/followups/complete", data={
        "csrf_token": token, "lead_id": 1, "stage": stage, "next_followup_date": "2030-01-02",
    })
    assert response.status_code == 302
    with closing(connect()) as conn:
        saved = stage in lead_services.EDITABLE_STAGES
        assert conn.execute("SELECT COUNT(*) FROM followups").fetchone()[0] == int(saved)
        row = conn.execute("SELECT stage, status, followup_count, next_followup_date FROM leads WHERE id = 1").fetchone()
        assert tuple(row) == ((stage, "active", 1, "2030-01-02") if saved else ("New Lead", "active", 0, "2026-12-27"))


@pytest.mark.parametrize("stale_role", [False, True])
def test_deactivation_requires_fresh_admin_even_for_assigned_leads(crm_web, stale_role):
    client, connect, token = crm_web
    with closing(connect()) as conn:
        conn.execute("UPDATE leads SET assigned_to_id = 11 WHERE id = 4")
        conn.commit()
    with client.session_transaction() as state:
        state.update(user_id=11, role="admin" if stale_role else "staff")
    assert client.get("/leads/deleted").status_code == 403
    for path in ("/leads/1/delete", "/leads/4/restore"):
        assert client.post(path, data={"csrf_token": token}).status_code == 403
    with closing(connect()) as conn:
        assert [row[0] for row in conn.execute("SELECT is_deleted FROM leads WHERE id IN (1,4) ORDER BY id")] == [0, 1]


def test_admin_can_deactivate_and_restore_own_institute_lead(crm_web):
    client, connect, token = crm_web
    assert client.post("/leads/1/delete").status_code == 400
    assert client.post("/leads/1/delete", data={"csrf_token": token}).status_code == 302
    assert "Own lead" in client.get("/leads/deleted").json["leads"]
    assert client.post("/leads/1/restore").status_code == 400
    assert client.post("/leads/1/restore", data={"csrf_token": token}).status_code == 302
    with closing(connect()) as conn:
        assert conn.execute("SELECT is_deleted FROM leads WHERE id = 1").fetchone()[0] == 0


def test_overdue_days_use_ist_date_at_midnight():
    day = datetime.fromisoformat("2026-12-31T20:00:00+00:00").astimezone(lead_services.IST).date()
    lead = {"next_followup_date": (day - timedelta(days=3)).isoformat(), "stage": "Interested"}
    assert lead_services.enrich_lead_for_crm(lead, today=day)["overdue_days"] == 3
    assert lead_services.enrich_lead_for_crm({**lead, "stage": "Lost"}, today=day)["overdue_days"] == 0


def test_owner_accountability_and_drilldown_use_matching_ist_cohorts(crm_web, monkeypatch):
    client, connect, _ = crm_web
    now = datetime.fromisoformat("2026-12-31T00:45:00+05:30")

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.astimezone().replace(tzinfo=None)

    monkeypatch.setattr(leads, "datetime", FixedClock)
    just_old_enough = (now - timedelta(hours=24)).astimezone().replace(tzinfo=None).isoformat()
    with closing(connect()) as conn:
        conn.execute("UPDATE leads SET created_at = ?, followup_count = NULL WHERE id = 1", (just_old_enough,))
        conn.execute("UPDATE leads SET created_at = '2026-12-28T15:00:00+05:30' WHERE id = 5")
        conn.executescript("""
            INSERT INTO leads (id, institute_id, assigned_to_id, name, stage, status, is_deleted, created_at)
            VALUES (6,2,11,'Offset old','New Lead','active',0,'2026-12-29T19:14:59+00:00'),
                   (7,2,11,'Offset recent','New Lead','active',0,'2026-12-30T00:45:01+05:30'),
                   (8,1,20,'Other tenant','New Lead','active',0,'2026-12-28T11:00:00+05:30');
            INSERT INTO followups (institute_id, lead_id, user_id, outcome, created_at)
            VALUES (2,5,11,'Call Later','2026-12-28T10:00:00+00:00'),
                   (2,5,11,'Call Later','2026-12-30T18:29:59+00:00'),
                   (2,5,11,'Call Later','2026-12-30T18:30:00+00:00'),
                   (2,5,11,'Connected','2026-12-31T00:15:00+05:30'),
                   (1,5,20,'Call Later','2026-12-28T14:30:00+05:30'),
                   (1,8,20,'Call Later','2026-12-31T00:30:00+05:30');
        """)

    response = client.get("/leads/")
    assert response.status_code == 200
    totals = response.json["accountability"]["totals"]
    assert totals == {"untouched": 2, "response": 30.0, "overdue": 2, "calls": 2, "rescheduled": 1}
    by_user = {user_id: metrics for user_id, _, metrics in response.json["accountability"]["users"]}
    assert by_user[11] == {"untouched": 2, "response": None, "overdue": 1, "calls": 2, "rescheduled": 0}
    assert by_user[10]["rescheduled"] == 1
    assert 20 not in by_user
    assert set(client.get("/leads/list?accountability=untouched&accountability_user=11").json["leads"]) == {
        "Own lead", "Offset old",
    }
    assert client.get("/leads/list?accountability=calls&accountability_user=11").json["leads"] == ["Admin lead"]
    assert client.get("/leads/list?accountability=rescheduled&accountability_user=20").json["leads"] == []
    assert client.get("/leads/reports").json["accountability"]["totals"] == totals


def test_owner_exception_feed_and_drilldown_require_fresh_admin(crm_web):
    client, connect, _ = crm_web
    now = datetime.now(lead_services.IST)
    with closing(connect()) as conn:
        for tenant, lead_id, action, description, age in [
            (2, 1, "lead_deleted", "fixture", 1),
            (2, 1, "lead_edited", '{"changes":{"stage":{"old":"Demo","new":"Interested"}}}', 2),
            (2, 1, "lead_edited", '{"changes":{"stage":{"old":"New Lead","new":"Contacted"}}}', 2),
            (2, 1, "lead_restored", "expired", 8),
            (1, 2, "lead_reassigned", "foreign", 1),
        ]:
            conn.execute("""
                INSERT INTO activity_logs (institute_id, module_name, record_id, action_type, description, created_at)
                VALUES (?, 'leads', ?, ?, ?, ?)
            """, (tenant, lead_id, action, description, (now - timedelta(days=age)).isoformat()))
        conn.commit()

    assert client.get("/leads/").json["exceptions"] == ["Lead deleted", "Stage rolled back"]
    with client.session_transaction() as state:
        state.update(user_id=11, role="staff")
    response = client.get("/leads/")
    assert response.json["exceptions"] == []
    assert response.json["accountability"] is None
    assert client.get("/leads/list?accountability=calls&accountability_user=10").status_code == 403
    assert client.get("/leads/reports").status_code == 403
    with client.session_transaction() as state:
        state.update(user_id=10, role="admin")
    with closing(connect()) as conn:
        conn.execute("UPDATE institute_memberships SET is_active = 0 WHERE user_id = 10")
        conn.commit()
    assert client.get("/leads/").status_code == 403


def test_initial_notes_are_locked_and_admin_changes_are_redacted(crm_web, capture_fields):
    client, connect, token = crm_web
    with closing(connect()) as conn:
        conn.execute("UPDATE leads SET notes = 'Initial fixture', stage = 'Demo' WHERE id = 1")
        conn.commit()
    with client.session_transaction() as state:
        state.update(user_id=11, role="staff")
    data = {"csrf_token": token, **capture_fields, "branch_id": 3,
            "notes": "replacement fixture", "stage": "Contacted"}
    assert client.post("/leads/1/edit", data=data).status_code == 403
    with closing(connect()) as conn:
        assert conn.execute("SELECT notes FROM leads WHERE id = 1").fetchone()[0] == "Initial fixture"
        assert conn.execute("SELECT COUNT(*) FROM activity_logs").fetchone()[0] == 0

    with client.session_transaction() as state:
        state.update(user_id=10, role="admin")
    assert client.post("/leads/1/edit", data=data).status_code == 302
    assert client.post("/leads/1/edit", data=data).status_code == 302
    with closing(connect()) as conn:
        rows = conn.execute("SELECT * FROM activity_logs").fetchall()
        assert len(rows) == 1
        row = rows[0]
        assert (row["institute_id"], row["action_type"], row["record_id"]) == (2, "lead_edited", 1)
        changes = json.loads(row["description"])["changes"]
        assert changes["stage"] == {"old": "Demo", "new": "Contacted"}
        assert changes["notes"] == {"old": "[redacted]", "new": "[redacted]"}
        assert "status" not in changes and "branch_id" not in changes
        assert "fixture" not in row["description"]
    assert "Initial notes edited · Stage rolled back" in client.get("/leads/").json["exceptions"]


def test_admin_reassign_and_mark_lost_write_tenant_scoped_audit_diffs(crm_web):
    client, connect, token = crm_web
    assert client.post("/leads/1/reassign", data={"csrf_token": token, "assigned_to_id": 20}).status_code == 302
    assert client.post("/leads/5/reassign", data={"csrf_token": token, "assigned_to_id": 11}).status_code == 302
    assert client.post("/leads/5/mark-lost", data={
        "csrf_token": token, "lost_reason": "No Response", "lost_note": "private fixture",
    }).location.endswith("#followup-form")
    assert client.post("/leads/5/mark-lost", data={
        "csrf_token": token, "lost_reason": "No Response",
    }).status_code == 302
    with closing(connect()) as conn:
        rows = conn.execute("SELECT * FROM activity_logs ORDER BY id").fetchall()
        assert [(r["institute_id"], r["record_id"], r["action_type"]) for r in rows] == [
            (2, 5, "lead_reassigned"), (2, 5, "lead_marked_lost"),
        ]
        assert json.loads(rows[0]["description"])["changes"] == {
            "assigned_to_id": {"old": "Own admin", "new": "Own staff"}
        }
        changes = json.loads(rows[1]["description"])["changes"]
        assert changes == {
            "stage": {"old": "Contacted", "new": "Lost"},
            "status": {"old": "active", "new": "lost"},
            "lost_reason": {"old": None, "new": "No Response"},
            "next_followup_date": {"old": "2026-12-28", "new": None},
        }


def test_quick_complete_stage_rollback_reaches_owner_feed(crm_web):
    client, connect, token = crm_web
    with closing(connect()) as conn:
        conn.execute("UPDATE leads SET stage = 'Demo' WHERE id = 1")
        conn.commit()
    assert client.post("/leads/followups/complete", data={
        "csrf_token": token, "lead_id": 1, "stage": "Interested", "next_followup_date": "2030-01-02",
    }).status_code == 302
    assert client.get("/leads/").json["exceptions"] == ["Stage rolled back"]


@pytest.mark.parametrize("with_columns", [False, True])
def test_optional_followup_time_on_capture_and_both_save_paths(crm_web, capture_fields, with_columns):
    client, connect, token = crm_web
    if with_columns:
        with closing(connect()) as conn:
            conn.executescript("""
                ALTER TABLE leads ADD COLUMN next_followup_time TEXT;
                ALTER TABLE followups ADD COLUMN next_followup_time TEXT;
            """)
    assert client.get("/leads/new").json["slot_options"] is with_columns
    response = client.post("/leads/new", data={
        "csrf_token": token, **capture_fields, "next_followup_time": "morning",
    })
    assert response.status_code == 302
    with closing(connect()) as conn:
        lead = dict(conn.execute("SELECT * FROM leads ORDER BY id DESC LIMIT 1").fetchone())
        assert lead.get("next_followup_time") == ("morning" if with_columns else None)
    for route, time_value, slot, expected in [
        (f"/leads/{lead['id']}/followups/new", "15:30", "afternoon", "15:30"),
        ("/leads/followups/complete", "", "evening", "evening"),
        ("/leads/followups/complete", "", "", None),
    ]:
        response = client.post(route, data={
            "csrf_token": token, "lead_id": lead["id"], "next_followup_date": "2030-01-02",
            "next_followup_exact": time_value, "next_followup_time": slot,
            "mode": "reschedule" if slot == "evening" else "complete", "outcome": "Connected",
        })
        assert response.status_code == 302
        with closing(connect()) as conn:
            saved_lead = dict(conn.execute("SELECT * FROM leads WHERE id = ?", (lead["id"],)).fetchone())
            history = dict(conn.execute("SELECT * FROM followups ORDER BY id DESC LIMIT 1").fetchone())
            assert saved_lead["next_followup_date"] == history["next_followup_date"] == "2030-01-02"
            assert saved_lead.get("next_followup_time") == history.get("next_followup_time") == (
                expected if with_columns else None
            )
            assert history["outcome"] == ("Call Later" if slot == "evening" else "Connected")
