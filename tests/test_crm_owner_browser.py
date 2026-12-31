"""Run with Playwright and Chrome installed to check the rendered CRM and its modal."""
from contextlib import closing
from datetime import datetime, timedelta
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from urllib.parse import urlsplit
import sys

import pytest

import db
from config import Config
from modules.leads.services import IST
from modules.notifications import database as notification_db


@pytest.fixture
def browser_client(tmp_path, monkeypatch):
    database_path = str(tmp_path / "isolated-crm.db")
    monkeypatch.setattr(Config, "DB_TYPE", "sqlite")
    monkeypatch.setattr(Config, "APP_ENV", "testing")
    monkeypatch.setattr(Config, "SESSION_COOKIE_SECURE", False)
    monkeypatch.setattr(db, "DB_PATH", database_path)
    monkeypatch.setattr(notification_db, "DB_PATH", database_path)
    previous_engine = notification_db._engine
    monkeypatch.setattr(notification_db, "_engine", None)
    with closing(db.get_conn()) as conn:
        # SQLite startup backfills this legacy table before its CREATE statement.
        conn.execute("CREATE TABLE lms_assignment_submissions (student_id INTEGER, assignment_id INTEGER)")
        conn.commit()
    spec = spec_from_file_location("crm_browser_test_app", Path(__file__).resolve().parents[1] / "app.py")
    module = module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    app = module.app
    app.config["TESTING"] = True

    now = datetime.now(IST)
    yesterday = (now.date() - timedelta(days=1)).isoformat()
    old = (now - timedelta(days=2)).isoformat()
    with closing(db.get_conn()) as conn:
        conn.executescript("""
            CREATE TABLE subscription_plans (
                id INTEGER PRIMARY KEY, code TEXT, name TEXT, features_json TEXT,
                branch_limit INTEGER, staff_limit INTEGER, student_limit INTEGER, storage_limit_bytes INTEGER
            );
            CREATE TABLE institute_subscriptions (
                id INTEGER PRIMARY KEY, institute_id INTEGER, plan_id INTEGER, status TEXT,
                trial_ends_at TEXT, grace_ends_at TEXT, feature_overrides_json TEXT,
                branch_limit_override INTEGER, staff_limit_override INTEGER,
                student_limit_override INTEGER, storage_limit_bytes_override INTEGER
            );
            INSERT INTO subscription_plans (id, code, name, features_json)
            VALUES (1, 'fixture', 'Fixture', '{"crm":true}');
            INSERT INTO institute_subscriptions (id, institute_id, plan_id, status)
            VALUES (1, 1, 1, 'active');
        """)
        conn.execute("""
            INSERT INTO institute_domains (institute_id, hostname, domain_type, status, created_at)
            VALUES (1, 'crm.test', 'custom', 'active', ?)
        """, (old,))
        conn.execute("""
            INSERT INTO users (id, institute_id, full_name, username, password_hash, role, created_at)
            VALUES (31, 1, 'Fixture administrator', 'crm-admin-fixture', 'test-only', 'admin', ?)
        """, (old,))
        conn.execute("""
            INSERT INTO institute_memberships (institute_id, user_id, membership_role, created_at, updated_at)
            VALUES (1, 31, 'institute_admin', ?, ?)
        """, (old, old))
        conn.execute("""
            INSERT INTO leads (id, institute_id, assigned_to_id, name, phone, created_at, next_followup_date,
                               next_followup_time, status, stage)
            VALUES (41, 1, 31, 'Synthetic enquiry', 'fixture', ?, ?, '14:30', 'active', 'New Lead')
        """, (old, yesterday))
        conn.execute("""
            INSERT INTO activity_logs (institute_id, user_id, action_type, module_name, record_id,
                                       description, created_at)
            VALUES (1, 31, 'lead_reassigned', 'leads', 41, 'fixture', ?)
        """, (old,))
        conn.commit()

    client = app.test_client()
    with client.session_transaction(base_url="http://crm.test") as state:
        state.update(user_id=31, role="admin", institute_id=1, can_view_all_branches=1)
    try:
        yield client
    finally:
        notification_db._engine.dispose()
        notification_db.SessionLocal.configure(bind=previous_engine)


def test_crm_owner_pages_and_followup_modal_fit_requested_viewports(request):
    playwright = pytest.importorskip("playwright.sync_api")
    client = request.getfixturevalue("browser_client")
    origin = "http://crm.test"

    def serve_local_crm(route):
        location = urlsplit(route.request.url)
        if location.hostname != "crm.test":
            route.abort()
            return
        path = location.path + (f"?{location.query}" if location.query else "")
        response = client.get(path, base_url=origin)
        route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.data)
        response.close()

    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel="chrome")
        page = browser.new_page()
        page.set_default_timeout(8000)
        page.route("**/*", serve_local_crm)
        for width in (320, 375, 768, 1024, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            for path in ("/leads/", "/leads/reports", "/leads/list?accountability=untouched",
                         "/leads/new", "/leads/41", "/leads/followups"):
                response = page.goto(origin + path)
                assert response.status == 200, path
                actual = page.evaluate("document.documentElement.scrollWidth")
                assert actual == width, (width, path, actual)
            complete = page.locator('[data-mode="complete"]:visible').first
            complete.click()
            modal = page.locator("#quickCompleteModal")
            modal.wait_for(state="visible")
            assert modal.locator("#qcNextExact").input_value() == "14:30"
            assert modal.locator("#qcNextSlot").input_value() == ""
            assert modal.locator(".modal-content").evaluate(
                "(element) => element.scrollWidth <= element.clientWidth"
            ), width
            modal.locator('[data-bs-dismiss="modal"]:visible').first.click()
            modal.wait_for(state="hidden")
            page.locator('[data-mode="reschedule"]:visible').first.click()
            modal.wait_for(state="visible")
            assert modal.locator("#qcOutcome").is_disabled()
        page.goto(origin + "/leads/")
        assert page.get_by_text("Owner Exceptions · Last 7 Days").is_visible()
        assert page.get_by_role("link", name="Untouched 24h+: 1").is_visible()
        page.get_by_role("link", name="Untouched 24h+: 1").click()
        assert page.get_by_role("link", name="Synthetic enquiry").is_visible()
        page.goto(origin + "/leads/41")
        assert page.get_by_text("14:30", exact=False).first.is_visible()
        with closing(db.get_conn()) as conn:
            conn.executescript("""
                ALTER TABLE followups DROP COLUMN next_followup_time;
                ALTER TABLE leads DROP COLUMN next_followup_time;
            """)
        for path in ("/leads/", "/leads/reports", "/leads/list", "/leads/new", "/leads/41", "/leads/followups"):
            assert page.goto(origin + path).status == 200, path
            assert page.locator("[data-followup-time]").count() == 0
        browser.close()
