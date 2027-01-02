from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import re
from urllib.parse import urlsplit
from uuid import uuid4

from flask import Flask
from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader
import pymysql
import pytest

import db
from config import Config
from extensions import csrf
from modules.certificates import certificates_bp, fulfillment
from mysql_fixture import mysql_server  # noqa: F401
from services.tenant_context import clear_tenant_cache, init_tenant_context


ROOT = Path(__file__).resolve().parents[1]
LIST = "/lms_admin/certificates"
ORIGIN = "http://certificate-fixture.test"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "DB_TYPE", "sqlite")
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "certificates.db"))
    with closing(db.get_conn()) as conn:
        # Legacy SQLite startup expects this table before its backfill.
        conn.execute("CREATE TABLE lms_assignment_submissions (student_id INTEGER, assignment_id INTEGER)")
        conn.commit()
    db.init_db()
    db.init_db()  # Existing startup adds tenant columns to earlier SQLite tables.
    with closing(db.get_conn()) as conn:
        conn.executescript("""
            INSERT INTO institutes (id, name, short_name, slug, created_at)
                VALUES (92, 'Fixture Two', 'Two', 'fixture-two', '2027-01-01');
            INSERT INTO institute_domains (institute_id, hostname, created_at)
                VALUES (1, 'certificate-fixture.test', '2027-01-01'),
                       (92, 'other-certificate-fixture.test', '2027-01-01');
            INSERT INTO users (id, institute_id, full_name, username, password_hash, role, created_at)
                VALUES (71, 1, 'Fixture Admin', 'fixture-admin', 'fixture', 'admin', '2027-01-01'),
                       (72, 1, 'Fixture Staff', 'fixture-staff', 'fixture', 'staff', '2027-01-01'),
                       (73, 92, 'Foreign Admin', 'fixture-foreign', 'fixture', 'admin', '2027-01-01');
            INSERT INTO institute_memberships
                (institute_id, user_id, membership_role, created_at, updated_at)
                VALUES (1, 71, 'institute_admin', '2027-01-01', '2027-01-01'),
                       (1, 72, 'staff', '2027-01-01', '2027-01-01'),
                       (92, 73, 'institute_admin', '2027-01-01', '2027-01-01');
            INSERT INTO students
                (id, institute_id, student_code, full_name, phone, joined_date, created_at, updated_at, portal_enabled)
                VALUES (71, 1, 'FIXTURE-1', 'Fixture Student', 'fixture', '2027-01-01', '2027-01-01', '2027-01-01', 1),
                       (92, 92, 'FIXTURE-2', 'Foreign Student', 'fixture', '2027-01-01', '2027-01-01', '2027-01-01', 1);
            INSERT INTO courses (id, institute_id, course_name, created_at)
                VALUES (71, 1, 'Fixture Course', '2027-01-01'), (92, 92, 'Foreign Course', '2027-01-01');
            INSERT INTO certificates
                (id, institute_id, certificate_number, student_id, course_id, template_id, snapshot_student_name,
                 snapshot_student_reg, snapshot_course_name, snapshot_course_duration, snapshot_completion_date,
                 issue_date, created_at, status)
                VALUES (71, 1, 'FIXTURE-ACTIVE', 71, 71, 1, 'Fixture Student', 'FIXTURE-1', 'Fixture Course',
                        '10 days', '2027-01-01', '2027-01-01', '2027-01-01', 'Active'),
                       (72, 1, 'FIXTURE-REVOKED', 71, 71, 1, 'Fixture Student', 'FIXTURE-1', 'Fixture Course',
                        '10 days', '2027-01-01', '2027-01-01', '2027-01-01', 'Revoked'),
                       (92, 92, 'FIXTURE-FOREIGN', 92, 92, 1, 'Foreign Student', 'FIXTURE-2', 'Foreign Course',
                        '10 days', '2027-01-01', '2027-01-01', '2027-01-01', 'Active');
        """)

    app = Flask(__name__, static_folder=str(ROOT / "static"))
    app.config.update(TESTING=True, SECRET_KEY="fixture", TENANT_RESOLUTION_MODE="observe")
    app.jinja_loader = ChoiceLoader([
        DictLoader({name: "" for name in (
            "includes/sidebar_master.html", "includes/mobile_nav_master.html",
            "includes/fab_menu_billing.html", "includes/fab_menu_lms.html", "includes/fab_menu_main.html",
        )}),
        FileSystemLoader(str(ROOT / "templates")),
    ])
    app.context_processor(lambda: {"company": {"company_name": "Fixture ERP"}})
    app.jinja_env.globals["storage_url"] = lambda filename: "/static/" + filename
    for endpoint in ("core.login", "core.dashboard", "leads.dashboard", "leads.followups_today"):
        app.add_url_rule("/" + endpoint, endpoint, lambda: "")
    init_tenant_context(app)
    csrf.init_app(app)
    app.register_blueprint(certificates_bp)
    clear_tenant_cache()
    try:
        yield app
    finally:
        clear_tenant_cache()


def login(client, user_id=71, role="admin", institute_id=1, *, student_id=None):
    with client.session_transaction(base_url=ORIGIN) as session:
        session.clear()
        session["institute_id"] = institute_id
        if student_id is not None:
            session["student_id"] = student_id
        else:
            session.update(user_id=user_id, role=role)


def token(client, path=LIST):
    page = client.get(path, base_url=ORIGIN)
    assert page.status_code == 200
    return re.search(r'<meta name="csrf-token" content="([^"]+)"', page.text)[1]


def post(client, csrf_token, action, cert_id=71, *, headers=None, query_string=None, **fields):
    return client.post(f"{LIST}/{cert_id}/fulfillment", base_url=ORIGIN, headers=headers, query_string=query_string,
                       data={"csrf_token": csrf_token, "action": action, **fields})


def test_json_fulfillment_lifecycle_matches_list_kpis(app):
    client = app.test_client()
    login(client)
    csrf_token = token(client)
    with closing(db.get_conn()) as conn:
        conn.execute("""
            INSERT INTO certificate_fulfillment (institute_id, certificate_id, fulfillment_status, created_at, updated_at)
            VALUES (92, 92, 'distributed', '2027-01-01', '2027-01-01'),
                   (92, 71, 'distributed', '2027-01-01', '2027-01-01')
        """)
        conn.commit()

    for action, fields, status, count, message in (
        ("mark_printed", {}, "printed", 1, "Marked Printed."),
        ("reprint", {}, "printed", 2, "Reprinted."),
        ("mark_distributed", {"handover_mode": "courier", "received_by": "Fixture Recipient",
                              "reference_note": "Fixture note", "distributed_date": "2026-01-02"},
         "distributed", 2, "Marked Distributed."),
        ("revert", {"reason": "Fixture correction", "expected_status": "distributed"},
         "printed", 2, "Fulfillment Reverted."),
        ("revert", {"reason": "Fixture correction", "expected_status": "printed"},
         "pending_print", 0, "Fulfillment Reverted."),
    ):
        headers = {"X-Requested-With": "fetch"} if action == "reprint" else {"Accept": "application/json"}
        response = post(client, csrf_token, action, headers=headers, **fields)
        assert response.status_code == 200
        result = response.json
        assert result["ok"] is True and result["cert_id"] == 71 and result["message"] == message
        assert result["physical_status"] == status and result["print_count"] == count
        assert bool(result["print_date"]) == bool(count)
        if status == "distributed":
            assert result["handover_date"] == "02 Jan"
            assert result["handover_mode"] == "courier" and result["handover_mode_label"] == "Courier"
            assert result["received_by"] == "Fixture Recipient" and result["reference_note"] == "Fixture note"
        else:
            assert result["handover_date"] == result["handover_mode_label"] == ""
            assert result["handover_mode"] is result["received_by"] is result["reference_note"] is None
        page = client.get(f"{LIST}?fulfillment=pending_print", base_url=ORIGIN)
        counts = {key: int(value) for key, value in re.findall(r'data-fulfillment-count="(\w+)">(\d+)', page.text)}
        assert result["fulfillment_counts"] == counts == {key: int(key == status) for key in fulfillment.LABELS}


def test_json_fulfillment_errors_preserve_csrf_role_tenant_and_availability(app):
    client = app.test_client()
    login(client, 72, "staff")
    csrf_token = token(client)
    headers = {"Accept": "application/json"}
    for response, status, fragment in (
        (post(client, "", "mark_printed", headers=headers), 400, "CSRF"),
        (post(client, csrf_token, "mark_distributed", headers=headers), 400, "handover mode"),
        (post(client, csrf_token, "revert", headers=headers, reason="Fixture"), 403, "permission"),
        (post(client, csrf_token, "mark_printed", 92, headers=headers), 404, "not found"),
    ):
        assert response.status_code == status
        assert response.json["ok"] is False and fragment.lower() in response.json["error"].lower()
    assert physical_state() is None

    with client.session_transaction(base_url=ORIGIN) as session:
        session.pop("user_id")
    response = post(client, csrf_token, "mark_printed", headers=headers)
    assert response.status_code == 403 and response.json["ok"] is False
    assert post(client, csrf_token, "mark_printed").status_code == 302

    login(client)
    csrf_token = token(client)
    with closing(db.get_conn()) as conn:
        conn.execute("DROP TABLE certificate_fulfillment")
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM certificate_audit_logs").fetchone()[0] == 0
    response = post(client, csrf_token, "mark_printed", headers=headers)
    assert response.status_code == 503
    assert response.json == {"ok": False, "error": fulfillment.UNAVAILABLE}


def test_fulfillment_redirect_keeps_filters_and_row_anchor(app):
    client = app.test_client()
    login(client)
    response = post(client, token(client), "mark_printed",
                    headers={"Accept": "*/*"}, query_string={"course": "Fixture Course"})
    assert response.status_code == 303
    location = urlsplit(response.location)
    assert location.path == LIST and location.fragment == "cert-71"
    assert location.query == "course=Fixture+Course"
    page = client.get(response.location, base_url=ORIGIN)
    assert '<tr id="cert-71">' in page.text and "Marked Printed." in page.text


def physical_state(cert_id=71):
    with closing(db.get_conn()) as conn:
        row = conn.execute(
            "SELECT * FROM certificate_fulfillment WHERE certificate_id = ? AND institute_id = 1", (cert_id,),
        ).fetchone()
        return dict(row) if row else None


def test_lifecycle_audit_and_admin_revert(app):
    client = app.test_client()
    login(client)
    csrf_token = token(client)
    assert physical_state() is None
    assert post(client, csrf_token, "mark_printed").status_code == 303
    assert post(client, csrf_token, "mark_printed").status_code == 400
    assert physical_state()["print_count"] == 1
    assert post(client, csrf_token, "reprint").status_code == 303
    assert physical_state()["print_count"] == 2
    assert post(client, csrf_token, "mark_distributed", handover_mode="in_person").status_code == 303
    distributed = physical_state()
    assert distributed["fulfillment_status"] == "distributed"
    assert distributed["received_by"] == "Fixture Student"
    assert distributed["distributed_at"] == datetime.now(fulfillment.IST).date().isoformat()
    assert post(client, csrf_token, "reprint").status_code == 303
    reprinted = physical_state()
    assert reprinted["print_count"] == 3
    for field in ("fulfillment_status", "distributed_at", "distributed_by", "handover_mode", "received_by"):
        assert reprinted[field] == distributed[field]
    assert post(client, csrf_token, "revert", reason="  ").status_code == 400
    assert post(client, csrf_token, "revert", reason="Fixture correction", expected_status="distributed").status_code == 303
    assert physical_state()["fulfillment_status"] == "printed"
    assert physical_state()["distributed_at"] is None
    assert post(client, csrf_token, "revert", reason="Duplicate", expected_status="distributed").status_code == 400
    assert post(client, csrf_token, "revert", reason="Print entry made in error").status_code == 303
    assert physical_state()["fulfillment_status"] == "pending_print"
    assert physical_state()["printed_at"] is None
    with closing(db.get_conn()) as conn:
        rows = conn.execute(
            """SELECT action, previous_status, new_status, reason FROM certificate_audit_logs
               WHERE certificate_id = 71 ORDER BY id"""
        ).fetchall()
    assert [row["action"] for row in rows] == [
        "Marked Printed", "Reprinted", "Marked Distributed", "Reprinted",
        "Fulfillment Reverted", "Fulfillment Reverted",
    ]
    assert tuple(rows[-2]) == ("Fulfillment Reverted", "distributed", "printed", "Fixture correction")
    audit = client.get(f"{LIST}/71/audit", base_url=ORIGIN)
    assert audit.status_code == 200
    assert "Fixture correction" in audit.text


@pytest.mark.parametrize("confirm_print", [False, True])
def test_distribution_from_pending_requires_explicit_print_confirmation(app, confirm_print):
    client = app.test_client()
    login(client)
    csrf_token = token(client)
    tomorrow = (datetime.now(fulfillment.IST).date() + timedelta(days=1)).isoformat()
    for invalid_fields in (
        {"handover_mode": "bad"},
        {"handover_mode": "representative", "received_by": " "},
        {"handover_mode": "courier", "received_by": "Fixture Recipient", "distributed_date": tomorrow},
        {"handover_mode": "in_person", "distributed_date": "20270101"},
        {"handover_mode": "in_person", "reference_note": "x" * 256},
    ):
        assert post(client, csrf_token, "mark_distributed", **invalid_fields).status_code == 400
    assert physical_state() is None
    fields = {"confirm_print": "1"} if confirm_print else {}
    assert post(client, csrf_token, "mark_distributed", handover_mode="courier",
                received_by="Fixture Recipient", distributed_date="2026-01-02",
                reference_note="Fixture reference", **fields).status_code == 303
    state = physical_state()
    assert state["fulfillment_status"] == "distributed"
    assert state["distributed_at"] == "2026-01-02"
    assert state["received_by"] == "Fixture Recipient"
    assert state["reference_note"] == "Fixture reference"
    assert state["print_count"] == int(confirm_print)
    assert bool(state["printed_at"]) == confirm_print
    assert state["printed_by"] == (71 if confirm_print else None)


def test_revoked_pending_count_staff_revert_and_csrf(app):
    client = app.test_client()
    login(client, 72, "staff")
    csrf_token = token(client)
    pending = client.get(f"{LIST}?fulfillment=pending_print", base_url=ORIGIN).text
    assert re.search(r"Pending Print</span>\s*<strong[^>]*>1</strong>", pending)
    assert "FIXTURE-ACTIVE" in pending and "FIXTURE-REVOKED" not in pending
    assert post(client, "", "mark_printed").status_code == 400
    assert physical_state() is None
    assert post(client, csrf_token, "mark_printed", cert_id=72).status_code == 400
    assert post(client, csrf_token, "mark_distributed", cert_id=72, handover_mode="in_person").status_code == 400
    assert physical_state(72) is None
    assert post(client, csrf_token, "mark_printed").status_code == 303
    assert post(client, csrf_token, "revert", reason="Fixture correction").status_code == 403
    assert physical_state()["fulfillment_status"] == "printed"
    printed = client.get(f"{LIST}?fulfillment=printed", base_url=ORIGIN).text
    assert "FIXTURE-ACTIVE" in printed and "FIXTURE-REVOKED" not in printed
    assert 'data-bs-target="#fulfillmentRevertModal"' not in printed


def test_tenant_isolation_and_fresh_account(app):
    with closing(db.get_conn()) as conn:
        conn.execute("""
            INSERT INTO certificate_fulfillment (institute_id, certificate_id, fulfillment_status, created_at, updated_at)
            VALUES (92, 92, 'distributed', '2027-01-01', '2027-01-01'),
                   (92, 71, 'distributed', '2027-01-01', '2027-01-01')
        """)
        conn.commit()
    client = app.test_client()
    login(client)
    csrf_token = token(client)
    page = client.get(LIST, base_url=ORIGIN).text
    assert "Fixture Course" in page and "Foreign Course" not in page
    assert "FIXTURE-FOREIGN" not in page
    assert re.search(r"Distributed</span>\s*<strong[^>]*>0</strong>", page)
    assert post(client, csrf_token, "mark_printed", cert_id=92).status_code == 404
    assert client.get(f"{LIST}/92/audit", base_url=ORIGIN).status_code == 404

    def browser_log(cert_id):
        return client.post(f"/api/certificates/{cert_id}/log-action", base_url=ORIGIN,
                           json={"action": "Printed"}, headers={"X-CSRFToken": csrf_token})

    assert browser_log(92).status_code == 404
    assert browser_log(71).status_code == 200
    with closing(db.get_conn()) as conn:
        conn.execute("UPDATE institute_memberships SET is_active = 0 WHERE user_id = 71")
        conn.commit()
    assert browser_log(71).status_code == 403
    assert post(client, csrf_token, "mark_printed").status_code == 403
    login(client, 73, institute_id=92)
    assert client.get(LIST, base_url=ORIGIN).status_code == 403


def test_missing_table_falls_back(app):
    client = app.test_client()
    login(client)
    with closing(db.get_conn()) as conn:
        conn.execute("DROP TABLE certificate_fulfillment")
        conn.commit()
    page = client.get(f"{LIST}?fulfillment=distributed", base_url=ORIGIN)
    assert page.status_code == 200
    assert fulfillment.UNAVAILABLE in page.text
    assert "FIXTURE-ACTIVE" in page.text
    assert 'disabled aria-describedby="trackingUnavailable"' in page.text
    assert post(client, token(client), "mark_printed").status_code == 503


def test_audit_failure_rolls_back_state(app, monkeypatch):
    client = app.test_client()
    login(client)
    csrf_token = token(client)

    def audit_failure(*args, **kwargs):
        raise RuntimeError("Fixture audit failure")

    monkeypatch.setattr(fulfillment, "log_certificate_action", audit_failure)
    with pytest.raises(RuntimeError, match="Fixture audit failure"):
        post(client, csrf_token, "mark_printed")
    assert physical_state() is None


def test_student_browser_print_is_audit_only(app):
    client = app.test_client()
    login(client, student_id=71)
    view = "/student/certificates/render/71"
    page = client.get(view, base_url=ORIGIN)
    assert page.status_code == 200
    assert re.search(r'window\.onafterprint = function\(\)\s*{\s*logActivity\("Printed"\)', page.text)
    response = client.post("/api/certificates/71/log-action", base_url=ORIGIN,
                           json={"action": "Printed"}, headers={"X-CSRFToken": token(client, view)})
    assert response.status_code == 200
    assert physical_state() is None
    with closing(db.get_conn()) as conn:
        row = conn.execute("SELECT action, performed_by FROM certificate_audit_logs").fetchone()
    assert tuple(row) == ("Printed", None)


def serve_fixture_requests(page, client):
    def serve_fixture(route):
        url = urlsplit(route.request.url)
        if url.netloc != urlsplit(ORIGIN).netloc:
            route.abort()
            return
        path = url.path + (f"?{url.query}" if url.query else "")
        response = client.open(path, base_url=ORIGIN, method=route.request.method,
                               data=route.request.post_data, headers=route.request.headers)
        route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.data)
        response.close()

    page.route("**/*", serve_fixture)


def test_fulfillment_ui_fits_and_distribution_modal_validates(app):
    playwright = pytest.importorskip("playwright.sync_api")
    client = app.test_client()
    login(client)

    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel="chrome")
        page = browser.new_page()
        page.set_default_timeout(8000)
        serve_fixture_requests(page, client)
        for width in (375, 768, 1024, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.goto(f"{ORIGIN}{LIST}/71/audit").status == 200
            assert page.evaluate("document.documentElement.scrollWidth") == width
            assert page.goto(ORIGIN + LIST).status == 200
            assert page.evaluate("document.documentElement.scrollWidth") == width
            page.get_by_role("link", name="Pending Print 1").click()
            assert "fulfillment=pending_print" in page.url
            page.get_by_role("button", name="Distribute", exact=True).click()
            modal = page.get_by_role("dialog", name="Distribute Certificate")
            modal.wait_for()
            assert modal.locator(".modal-content").evaluate("(el) => el.scrollWidth <= el.clientWidth")
            assert modal.get_by_label("Also confirm that it was printed").is_visible()
            modal.get_by_label("Handover mode").select_option("courier")
            assert modal.get_by_label("Received by").evaluate("(el) => el.required")
            modal.get_by_label("Handover mode").select_option("in_person")
            assert not modal.get_by_label("Received by").evaluate("(el) => el.required")
            modal.get_by_role("button", name="Cancel").click()
            modal.wait_for(state="hidden")
        login(client, student_id=71)
        assert page.goto(ORIGIN + "/student/certificates/render/71").status == 200
        with page.expect_response("**/api/certificates/71/log-action") as event:
            page.evaluate("window.dispatchEvent(new Event('afterprint'))")
        assert event.value.status == 200
        assert physical_state() is None
        browser.close()


@pytest.mark.parametrize("width", [375, 768, 1024, 1440])
def test_fetch_updates_fulfillment_without_jumping_and_renders_recipient_as_text(app, width):
    playwright = pytest.importorskip("playwright.sync_api")
    client = app.test_client()
    login(client)
    with closing(db.get_conn()) as conn:
        conn.executemany("""
            INSERT INTO certificates
                (id, institute_id, certificate_number, student_id, course_id, template_id, snapshot_student_name,
                 snapshot_student_reg, snapshot_course_name, snapshot_course_duration, snapshot_completion_date,
                 issue_date, created_at, status)
            SELECT ?, institute_id, ?, student_id, course_id, template_id, snapshot_student_name,
                   snapshot_student_reg, snapshot_course_name, snapshot_course_duration, snapshot_completion_date,
                   issue_date, created_at, status
            FROM certificates WHERE id = 71
        """, [(cert_id, f"FIXTURE-{cert_id}") for cert_id in range(100, 130)])
        conn.commit()

    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": width, "height": 800})
        page.set_default_timeout(8000)
        serve_fixture_requests(page, client)
        page.goto(f"{ORIGIN}{LIST}?fulfillment=pending_print")
        row = page.locator("#cert-71")
        toast = page.locator("#fulfillmentToast")
        page.evaluate("window.pageWasNotReloaded = true")

        def position():
            return page.evaluate("() => [window.scrollY, document.getElementById('certificateList').scrollLeft]")

        mark_printed = row.get_by_role("button", name="Mark Printed")
        mark_printed.scroll_into_view_if_needed()
        initial = position()
        assert initial[0] > 0
        if width == 375:
            assert initial[1] > 0
        assert mark_printed.evaluate("(button) => { button.click(); button.click(); return button.disabled; }")
        playwright.expect(toast).to_have_text("Marked Printed.")
        assert position() == initial
        playwright.expect(row.locator("[data-fulfillment-filter-note]")).to_be_visible()
        playwright.expect(page.locator('[data-fulfillment-count="pending_print"]')).to_have_text("30")
        playwright.expect(page.locator('[data-fulfillment-count="printed"]')).to_have_text("1")
        playwright.expect(row.locator("[data-fulfillment-date]")).to_contain_text("×1")

        reprint = row.get_by_role("button", name="Reprint")
        reprint.evaluate("(button) => button.click()")
        playwright.expect(row.locator("[data-fulfillment-date]")).to_contain_text("×2")
        assert position() == initial
        reprint.evaluate("(button) => { button.form.elements.csrf_token.value = ''; button.click(); }")
        playwright.expect(toast).to_contain_text("CSRF")
        playwright.expect(reprint).to_be_enabled()
        assert position() == initial and physical_state()["print_count"] == 2

        row.get_by_role("button", name="Distribute").evaluate("(button) => button.click()")
        distribution = page.get_by_role("dialog", name="Distribute Certificate")
        distribution.get_by_label("Handover mode").select_option("courier")
        recipient = "<strong data-fixture>Fixture recipient</strong>"
        reference = "<em data-fixture>Fixture reference</em>"
        distribution.get_by_label("Received by").fill(recipient)
        distribution.get_by_label("Reference note (optional)").fill(reference)
        distribution.get_by_role("button", name="Record Distribution").click()
        playwright.expect(toast).to_have_text("Marked Distributed.")
        distribution.wait_for(state="hidden")
        playwright.expect(row.locator("[data-fulfillment-recipient]")).to_have_text(f"{recipient} · {reference}")
        playwright.expect(row.locator("[data-fixture]")).to_have_count(0)
        playwright.expect(page.locator('[data-fulfillment-count="distributed"]')).to_have_text("1")
        assert position() == initial

        page.evaluate("window.scrollTo({top: document.documentElement.scrollHeight, behavior: 'instant'})")
        bottom = position()
        row.get_by_role("button", name="Revert").evaluate("(button) => button.click()")
        revert = page.get_by_role("dialog", name="Revert Fulfillment")
        revert.get_by_label("Reason").fill("Fixture correction")
        revert.get_by_role("button", name="Confirm Revert").click()
        playwright.expect(toast).to_have_text("Fulfillment Reverted.")
        revert.wait_for(state="hidden")
        playwright.expect(row.locator("[data-fulfillment-badge]")).to_have_text("Printed")
        playwright.expect(row.locator("[data-fulfillment-recipient]")).to_be_hidden()
        playwright.expect(page.locator('[data-fulfillment-count="distributed"]')).to_have_text("0")
        assert position() == bottom
        assert page.evaluate("window.pageWasNotReloaded") is True
        assert page.evaluate("document.documentElement.scrollWidth") == width
        playwright.expect(toast).to_be_hidden(timeout=4500)
        browser.close()


def test_mysql_manual_migration_and_fulfillment_write(mysql_server):
    name = "certificate_test_" + uuid4().hex[:16]
    with closing(pymysql.connect(**mysql_server)) as admin:
        with admin.cursor() as cursor:
            cursor.execute(f"CREATE DATABASE {name}")
        try:
            with closing(pymysql.connect(**mysql_server, database=name)) as raw:
                conn = db.MySQLConnectionWrapper(raw)
                assert not fulfillment.tracking_available(conn)
                sql = (ROOT / "migrations/20270102_certificate_fulfillment.sql").read_text()
                ddl = "\n".join(line for line in sql.splitlines() if not line.startswith("--"))
                with raw.cursor() as cursor:
                    cursor.execute(ddl)
                    cursor.execute(ddl)
                    cursor.execute("""
                        CREATE TABLE certificate_audit_logs (
                            certificate_id INT, action VARCHAR(24), previous_status VARCHAR(24),
                            new_status VARCHAR(24), reason VARCHAR(255), performed_by INT,
                        ip_address VARCHAR(255), user_agent VARCHAR(255), created_at VARCHAR(40), institute_id INT
                        ) ENGINE=InnoDB
                    """)
                assert fulfillment.tracking_available(conn)
                cert = {"id": 71, "institute_id": 1, "snapshot_student_name": "Fixture Student"}
                for action in ("mark_printed", "reprint", "mark_distributed"):
                    fulfillment.update_fulfillment(
                        conn, cert, {"id": 71}, {"action": action, "handover_mode": "in_person"}, None, "",
                    )
                    conn.commit()
                state = conn.execute("SELECT * FROM certificate_fulfillment").fetchone()
                assert state["fulfillment_status"] == "distributed" and state["print_count"] == 2
                assert conn.execute("SELECT COUNT(*) AS n FROM certificate_audit_logs").fetchone()["n"] == 3
        finally:
            with admin.cursor() as cursor:
                cursor.execute(f"DROP DATABASE {name}")
