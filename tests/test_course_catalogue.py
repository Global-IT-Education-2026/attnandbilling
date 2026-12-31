"""Course catalogue tests using the real Flask page and a disposable SQLite database."""
from contextlib import closing
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import re
import sqlite3
import sys
from urllib.parse import urlsplit

from flask import template_rendered
import pytest

from config import Config
import db
from modules.billing import routes as billing
from modules.notifications import database as notification_db
from services import course_fee_components as fees
from services.tenant_context import clear_tenant_cache


ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "http://catalogue.test"
PATH = "/billing/courses"


@pytest.fixture
def catalogue(tmp_path, monkeypatch):
    database = tmp_path / "catalogue.db"
    monkeypatch.setattr(Config, "DB_TYPE", "sqlite")
    monkeypatch.setattr(Config, "APP_ENV", "testing")
    monkeypatch.setattr(Config, "SESSION_COOKIE_SECURE", False)
    monkeypatch.setattr(Config, "SQLALCHEMY_DATABASE_URI", f"sqlite:///{database.as_posix()}")
    monkeypatch.setattr(db, "DB_PATH", str(database))
    monkeypatch.setattr(notification_db, "DB_PATH", str(database))
    previous_engine = notification_db._engine
    monkeypatch.setattr(notification_db, "_engine", None)
    with closing(db.get_conn()) as conn:
        # SQLite startup backfills this legacy table before creating it.
        conn.execute("CREATE TABLE lms_assignment_submissions (student_id INTEGER, assignment_id INTEGER)")
        conn.commit()

    spec = spec_from_file_location("catalogue_test_app", ROOT / "app.py")
    module = module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    app = module.app
    app.config["TESTING"] = True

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
            VALUES (1, 'fixture', 'Fixture', '{"finance":true,"smart_counselling":true}');
            INSERT INTO institute_subscriptions (id, institute_id, plan_id, status)
            VALUES (1, 1, 1, 'active');
            INSERT INTO institutes (id, name, short_name, slug, created_at)
            VALUES (2, 'Other Institute', 'Other Institute', 'other-institute', '2026-01-01');
            INSERT INTO institute_domains (institute_id, hostname, domain_type, status, created_at)
            VALUES (1, 'catalogue.test', 'custom', 'active', '2026-01-01');
            INSERT INTO users (id, institute_id, full_name, username, password_hash, role, created_at)
            VALUES (31, 1, 'Fixture Administrator', 'catalogue-admin', 'test-only', 'admin', '2026-01-01'),
                   (32, 1, 'Fixture Staff', 'catalogue-staff', 'test-only', 'staff', '2026-01-01');
            INSERT INTO institute_memberships (institute_id, user_id, membership_role, created_at, updated_at)
            VALUES (1, 31, 'institute_admin', '2026-01-01', '2026-01-01'),
                   (1, 32, 'staff', '2026-01-01', '2026-01-01');
            INSERT INTO courses
                (id, institute_id, course_name, duration, duration_hours, fee, course_domain,
                 course_category, show_on_website, is_active, created_at)
            VALUES (101, 1, 'Excel Essentials', NULL, 45, 5500, 'Office Tools', 'Short Term', 1, 1, '2026-01-01'),
                   (102, 1, 'Office Productivity', NULL, 60, 13000, 'Office Tools', 'Certificate Course', 0, 1, '2026-01-01'),
                   (103, 1, 'Office Administration', NULL, 90, 30000, 'Office Tools', 'Diploma', 0, 1, '2026-01-01'),
                   (104, 1, 'Tally Foundations', '6 weeks', NULL, 125000.50, NULL, NULL, 0, 1, '2026-01-01'),
                   (105, 1, 'Archived Course', NULL, 30, 4500, 'Archive Domain', 'Bootcamp', 0, 0, '2026-01-01'),
                   (201, 2, 'Foreign Course', NULL, 20, 900, 'Foreign Domain', 'Foreign Category', 1, 1, '2026-01-01');
        """)
        fees.replace(conn.cursor(), 1, 101, "GIT - 101", fees.component_values((1000, 500, 4000)))
        fees.replace(conn.cursor(), 1, 105, "GIT - 105", fees.component_values((1000, 500, 3000)))
        fees.replace(conn.cursor(), 2, 201, "FOREIGN-CODE", fees.component_values((100, 200, 600)))
        fees.replace(conn.cursor(), 2, 104, "CROSS-TENANT", fees.component_values((10, 20, 40)))
        fees.replace(conn.cursor(), 1, 201, "COURSE-OWNER-MISMATCH", fees.component_values((10, 20, 40)))
        conn.commit()

    def read_only_connection():
        conn = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(billing, "get_conn", read_only_connection)
    clear_tenant_cache("catalogue.test")
    try:
        yield app
    finally:
        clear_tenant_cache("catalogue.test")
        notification_db._engine.dispose()
        notification_db.SessionLocal.configure(bind=previous_engine)


def client_for(app, role="admin"):
    client = app.test_client()
    with client.session_transaction(base_url=ORIGIN) as state:
        state.update(user_id=31 if role == "admin" else 32, role=role, institute_id=1,
                     username=f"Fixture {role}", can_view_all_branches=1)
    return client


def card_html(page, course_id):
    return re.search(rf'<article [^>]*data-course-id="{course_id}".*?</article>', page, re.S)[0]


def test_active_default_breakup_and_read_only_get(catalogue):
    contexts = []

    def capture(sender, template, context, **extra):
        contexts.append(context)

    with template_rendered.connected_to(capture, catalogue):
        response = client_for(catalogue).get(PATH, base_url=ORIGIN)
    assert response.status_code == 200
    context, = contexts
    assert context["active_count"] == 4
    assert context["active_breakup_count"] == 1
    assert context["domains"] == ("Archive Domain", "Office Tools", "Other / Uncategorized")
    assert context["categories"] == ["Bootcamp", "Certificate Course", "Diploma", "Short Term"]
    assert "<option value=\"active\" selected>Active only</option>" in response.text
    assert re.search(r'data-status="inactive"[^>]+hidden>', response.text)
    components = context["fee_breakups_by_course"][101]
    assert [(row["component_key"], row["amount"], row["is_refundable"], row["allow_discount"])
            for row in components] == [
        ("registration", 1000, 0, 0),
        ("materials_vouchers", 500, 0, 0),
        ("tuition", 4000, 1, 1),
    ]
    for text in ("GIT - 101", "45 Hours", "₹5,500", "₹1,000", "₹500", "₹4,000",
                 "Non-refundable", "Discount eligible", "Discounts apply to Tuition Fee only.",
                 "Study Materials, Software Licenses &amp; Certification Vouchers Fee"):
        assert text in response.text


def test_catalogue_excludes_other_institutes_and_renders_legacy_fees(catalogue):
    response = client_for(catalogue).get(PATH, base_url=ORIGIN)
    assert response.status_code == 200
    for text in ("Foreign Course", "Foreign Domain", "Foreign Category", "FOREIGN-CODE",
                 "CROSS-TENANT", "COURSE-OWNER-MISMATCH"):
        assert text not in response.text
    legacy = card_html(response.text, 104)
    assert "₹1,25,000.50" in legacy
    assert "6 weeks" in legacy
    assert "Single-fee course" in legacy
    assert "Fee Breakup" not in legacy


def test_catalogue_falls_back_when_fee_table_is_missing(catalogue):
    with closing(db.get_conn()) as conn:
        conn.execute("DROP TABLE course_fee_components")
        conn.commit()
    response = client_for(catalogue).get(PATH, base_url=ORIGIN)
    assert response.status_code == 200
    assert "Excel Essentials" in response.text and "₹5,500" in response.text
    assert "GIT - 101" not in card_html(response.text, 101)
    assert '<section class="catalogue-breakup">' not in response.text


def test_catalogue_admin_actions_and_authentication(catalogue):
    assert catalogue.test_client().get(PATH, base_url=ORIGIN).status_code == 302
    admin = client_for(catalogue).get(PATH, base_url=ORIGIN)
    staff = client_for(catalogue, "staff").get(PATH, base_url=ORIGIN)
    assert staff.status_code == admin.status_code == 200
    for link in ('href="/billing/course/new"', 'href="/billing/course/101/edit"',
                 'href="/smart-counselling/course-intelligence/101"',
                 'method="POST" action="/billing/course/101/toggle_active"',
                 'method="POST" action="/billing/course/101/toggle_website"'):
        assert link in admin.text
        assert link not in staff.text
    for prompt in ("Deactivate this course?", "Activate this course?", "Remove from website?",
                   "Add this course to the public website?"):
        assert f"confirm('{prompt}')" in admin.text
    assert "Archived Course" not in staff.text


def test_catalogue_browser_filters_responsive_and_print(catalogue):
    playwright = pytest.importorskip("playwright.sync_api")
    client = client_for(catalogue)

    def serve_fixture(route):
        location = urlsplit(route.request.url)
        if location.hostname != "catalogue.test":
            route.abort()
            return
        with client.get(location.path, query_string=location.query, base_url=ORIGIN) as response:
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.data)

    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel="chrome")
        page = browser.new_page()
        page.set_default_timeout(5000)
        page.route("**/*", serve_fixture)
        assert page.goto(ORIGIN + PATH).status == 200
        cards = page.locator(".catalogue-card:visible")
        archived = page.get_by_role("heading", name="Archived Course")
        search = page.get_by_role("searchbox")
        status = page.get_by_label("Status", exact=True)
        prospect = page.get_by_role("button", name="Prospect View")
        office_grid = page.locator('[data-domain="Office Tools"] .catalogue-grid')
        columns = "(grid) => getComputedStyle(grid).gridTemplateColumns.split(' ').length"
        screenshot_dir = os.environ.get("COURSE_CATALOGUE_SCREENSHOTS")

        assert cards.count() == 4
        for width, expected_columns in ((320, 1), (375, 1), (768, 2), (1024, 2), (1440, 3)):
            page.set_viewport_size({"width": width, "height": 950})
            assert page.evaluate("document.documentElement.scrollWidth - innerWidth") == 0, width
            assert office_grid.evaluate(columns) == expected_columns
            if screenshot_dir and width in (375, 1440):
                page.screenshot(path=Path(screenshot_dir) / f"course-catalogue-{width}.png", full_page=True)
        assert page.locator('form[action$="/toggle_active"] input[name="csrf_token"]').count() == 5

        for query, name in (("GIT - 101", "Excel Essentials"), ("git101", "Excel Essentials"),
                            ("excel", "Excel Essentials"), ("tally", "Tally Foundations")):
            search.fill(query)
            assert cards.count() == 1
            assert cards.get_by_role("heading", name=name).is_visible()
        search.fill("")
        page.get_by_role("button", name="Diploma", exact=True).click()
        assert cards.count() == 1
        assert page.get_by_role("heading", name="Office Administration").is_visible()
        page.get_by_role("button", name="All", exact=True).click()
        page.get_by_label("Domain", exact=True).select_option("Other / Uncategorized")
        assert cards.count() == 1
        page.get_by_label("Has Fee Breakup").check()
        assert cards.count() == 0
        assert page.locator(".catalogue-domain:visible").count() == 0
        page.get_by_role("button", name="Reset filters").click()
        assert cards.count() == 4

        status.select_option("inactive")
        assert archived.is_visible()
        prospect.click()
        assert prospect.get_attribute("aria-pressed") == "true"
        assert not archived.is_visible()
        assert cards.count() == 4
        assert page.locator(".catalogue-admin:visible").count() == 0
        assert not page.locator(".erp-sidebar").is_visible()
        if screenshot_dir:
            page.screenshot(path=Path(screenshot_dir) / "course-catalogue-prospect.png", full_page=True)
        prospect.click()
        assert status.input_value() == "inactive"
        assert archived.is_visible()
        status.select_option("all")
        assert cards.count() == 5
        page.get_by_label("Website", exact=True).select_option("1")
        assert cards.count() == 1
        page.get_by_label("Website", exact=True).select_option("")
        status.select_option("active")
        excel = cards.filter(has_text="Excel Essentials")
        excel.get_by_text("Official fee labels").click()
        assert excel.get_by_text("Non-Refundable Registration Fee", exact=True).is_visible()
        page.evaluate("window.print = () => { window.brochurePrinted = true; }")
        page.get_by_role("button", name="Print Brochure").click()
        assert page.evaluate("window.brochurePrinted")
        page.emulate_media(media="print")
        for width in (320, 375, 768, 1024, 1440):
            page.set_viewport_size({"width": width, "height": 950})
            assert office_grid.evaluate(columns) == 2
            assert page.evaluate("document.documentElement.scrollWidth - innerWidth") == 0, width
        assert not page.locator(".erp-sidebar").is_visible()
        assert not page.locator(".catalogue-filters").is_visible()
        assert page.locator(".catalogue button:visible").count() == 0
        assert page.get_by_text("₹5,500", exact=True).is_visible()
        assert excel.get_by_text("₹4,000", exact=True).is_visible()
        if screenshot_dir:
            page.pdf(path=Path(screenshot_dir) / "course-catalogue-brochure.pdf", format="A4")
        browser.close()
