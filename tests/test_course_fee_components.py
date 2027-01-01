"""Course fee breakups through the real billing routes on disposable databases."""
from contextlib import closing
from html import unescape
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from unittest.mock import MagicMock, Mock

from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader
import pytest

import db
from mysql_fixture import mysql_server
from modules.accuracy import routes as accuracy
from modules.baddebt.routes import baddebt_bp
from modules.billing import routes as billing
from ops import seed_new_courses_2027 as catalogue
from services import course_fee_components as fees, finance_ledger as ledger
from test_billing_reconciliation import ddl, scalar, web
from test_erp_accuracy import connection, release_connection


ROOT = Path(__file__).resolve().parents[1]
COURSE = "CCOM"
AMOUNTS = (1000, 500, 3500)
LABELS = tuple(label for _, label, _ in fees.COMPONENTS)
DESCRIPTIONS = tuple(f"{COURSE} — {label}" for label in LABELS)


def install_fee_schema(conn):
    if hasattr(conn, "_conn"):
        migration = ROOT / "migrations" / "20261231_course_fee_components.sql"
        ddl(conn, migration.read_text(encoding="utf-8").split(";", 1)[0])
    else:
        fees.init_sqlite_schema(conn)


@pytest.fixture
def course_web(web, monkeypatch):
    with closing(web.connect()) as conn:
        install_fee_schema(conn)
        for name, kind in (
            ("course_domain", "VARCHAR(100)"), ("course_category", "VARCHAR(100)"),
            ("show_on_website", "INTEGER DEFAULT 0"), ("duration_hours", "INTEGER"),
            ("course_slug", "VARCHAR(100)"),
        ):
            ddl(conn, f"ALTER TABLE courses ADD COLUMN {name} {kind}")
        ddl(conn, """CREATE TABLE lms_programs (
            id INTEGER PRIMARY KEY, course_id INTEGER, institute_id INTEGER, program_name VARCHAR(100),
            is_active INTEGER, is_deleted INTEGER
        )""")
        ddl(conn, "CREATE TABLE lms_course_program_map (program_id INTEGER, course_id INTEGER)")
        ddl(conn, """CREATE TABLE lms_student_program_access (
            student_id INTEGER, program_id INTEGER, access_start_date VARCHAR(32),
            access_status VARCHAR(32), is_active INTEGER, created_at VARCHAR(32), updated_at VARCHAR(32)
        )""")
        conn.execute("INSERT INTO lms_programs VALUES (1,2,7,'Synthetic local program',1,0),(8,2,8,'Foreign program',1,0)")
        fees.replace(conn.cursor(), 7, 2, "TEST - 102", fees.component_values(AMOUNTS))
        fees.replace(conn.cursor(), 8, 8, "FOREIGN-CODE", fees.component_values((10, 20, 70)))
        conn.commit()

    # The general billing fixture stubs this side effect. Exercise the actual LMS grant here.
    monkeypatch.setattr(billing, "_provision_program_access_for_course", provision_program_access)
    monkeypatch.setattr(accuracy, "get_conn", web.connect)
    monkeypatch.setattr(accuracy, "get_current_institute_id", lambda: 7)
    web.app.register_blueprint(accuracy.accuracy_bp, url_prefix="/accuracy")
    web.app.register_blueprint(baddebt_bp, url_prefix="/baddebt")
    web.app.add_url_rule("/attendance", endpoint="attendance.student_attendance_history", view_func=lambda: "")
    web.app.add_url_rule("/lms-progress", endpoint="lms_admin.view_student_progress", view_func=lambda: "")
    web.app.jinja_loader = ChoiceLoader([
        DictLoader({"base.html": """
            {% with messages = get_flashed_messages() %}{{ messages|join(' ') }}{% endwith %}
            {% block title %}{% endblock %}{% block extra_css %}{% endblock %}{% block content %}{% endblock %}
        """}),
        FileSystemLoader(str(ROOT / "templates")),
    ])
    web.app.jinja_env.filters["format_ist_datetime"] = str
    web.app.jinja_env.globals.update(company={"company_short_name": "Test"}, csrf_token=lambda: "test")
    return web


provision_program_access = billing._provision_program_access_for_course


def invoice_form(discounts=("0", "0", "250.25")):
    return {
        "form_token": "invoice-test", "student_id": "1", "invoice_branch_id": "1",
        "invoice_date": "2026-05-01", "installment_type": "full", "full_due_date": "2026-05-02",
        "admission_mode": "new", "item_course_id[]": ["2"] * 3, "item_course_name[]": list(DESCRIPTIONS),
        "item_qty[]": ["1"] * 3, "item_rate[]": list(AMOUNTS), "item_discount[]": list(discounts),
    }


def post_invoice(web, form):
    web.login()
    response = web.client.post("/billing/invoice/new", data=form)
    with web.client.session_transaction() as state:
        messages = state.get("_flashes", [])
    return response, messages


def create_invoice(web, form):
    response, messages = post_invoice(web, form)
    assert response.status_code == 302 and response.location != "/billing/invoice/new", messages
    return int(response.location.rsplit("/", 1)[-1])


def test_legacy_course_still_books_a_single_discountable_line(course_web):
    form = invoice_form()
    form.update({
        "item_course_id[]": "1", "item_course_name[]": "DFA", "item_qty[]": "1",
        "item_rate[]": "12000", "item_discount[]": "50",
    })
    invoice_id = create_invoice(course_web, form)
    with closing(course_web.connect()) as conn:
        rows = conn.execute(
            "SELECT description, discount, line_total FROM invoice_items WHERE invoice_id = ?", (invoice_id,)
        ).fetchall()
        assert [tuple(dict(row).values()) for row in rows] == [("DFA", 50, 11950)]


def test_fee_breakup_posts_one_admission_and_balances_after_receipt(course_web):
    form = invoice_form()
    form.update(installment_type="custom", installment_count=2, due_date_1="2026-05-02",
                due_date_2="2026-06-02", amount_due_1="2000", amount_due_2="2749.75")
    invoice_id = create_invoice(course_web, form)
    with closing(course_web.connect()) as conn:
        items = conn.execute("SELECT * FROM invoice_items WHERE invoice_id = ? ORDER BY id", (invoice_id,)).fetchall()
        assert [(row["course_id"], row["description"], ledger.paise(row["line_total"])) for row in items] == [
            (2, DESCRIPTIONS[0], 100000), (2, DESCRIPTIONS[1], 50000), (2, DESCRIPTIONS[2], 324975),
        ]
        links = conn.execute("""
            SELECT a.item_id, a.admission_id
            FROM invoice_item_admissions a JOIN invoice_items i ON i.id = a.item_id
            WHERE i.invoice_id = ? ORDER BY a.item_id
        """, (invoice_id,)).fetchall()
        assert [row["item_id"] for row in links] == [row["id"] for row in items]
        assert len({row["admission_id"] for row in links}) == 1
        admission_id = links[0]["admission_id"]
        assert conn.execute("SELECT COUNT(*) AS n FROM course_admissions WHERE course_id=2").fetchone()["n"] == 1
        assert conn.execute("SELECT COUNT(*) AS n FROM lms_student_program_access").fetchone()["n"] == 1
        assert conn.execute("SELECT program_id FROM lms_student_program_access").fetchone()["program_id"] == 1
        posting = conn.execute("SELECT snapshot_json FROM invoice_postings WHERE invoice_id = ?", (invoice_id,)).fetchone()
        snapshot = json.loads(posting["snapshot_json"])
        assert [row["description"] for row in snapshot["items"]] == list(DESCRIPTIONS)
        assert ledger.paise(snapshot["invoice"]["total_amount"]) == 474975

    response = course_web.client.post(f"/billing/receipt/new?invoice_id={invoice_id}", data={
        "collection_branch_id": "1", "payment_channel": "branch", "payment_mode": "cash",
        "receipt_date": "2026-05-02", "amount_received": "2150.50", "request_key": "fee-collection",
    })
    assert response.status_code == 302
    with closing(course_web.connect()) as conn:
        assert ledger.totals(conn, 7, invoice_id)["outstanding"] == 259925
        plan = conn.execute("""
            SELECT amount_paid, status FROM installment_plans WHERE invoice_id = ? ORDER BY installment_no
        """, (invoice_id,)).fetchall()
        assert [(ledger.paise(row["amount_paid"]), row["status"]) for row in plan] == [
            (200000, "paid"), (15050, "partially_paid"),
        ]

    for path in (f"/invoice/{invoice_id}", f"/invoice/{invoice_id}/print",
                 f"/student/1/enrollment-agreement/{invoice_id}"):
        page = course_web.client.get("/billing" + path)
        assert page.status_code == 200
        for label in LABELS:
            assert label.replace("&", "&amp;") in page.text
        for value in ("4749.75", "2150.50", "2599.25", "250.25", "3249.75"):
            assert value in page.text, (path, value)

    form.update(installment_type="full", admission_mode="existing")
    form["item_admission_id[]"] = [admission_id] * 3
    create_invoice(course_web, form)
    assert scalar(course_web, "SELECT COUNT(*) FROM course_admissions WHERE course_id=2") == 1
    assert scalar(course_web, "SELECT COUNT(*) FROM lms_student_program_access") == 1


@pytest.mark.parametrize("index", [0, 1])
def test_protected_discount_rejected_on_new_and_legacy_edit(course_web, monkeypatch, index):
    form = invoice_form()
    form["item_discount[]"][index] = "0.01"
    response, messages = post_invoice(course_web, form)
    assert response.location == "/billing/invoice/new"
    assert any(f"Discounts are not allowed on {LABELS[index]}" in text for _, text in messages)
    assert scalar(course_web, "SELECT COUNT(*) FROM invoices") == 3

    monkeypatch.setattr(ledger, "available", lambda conn: False)
    response = course_web.client.post("/billing/invoice/1/edit", data=form)
    assert response.location == "/billing/invoice/1/edit"
    with course_web.client.session_transaction() as state:
        assert any(f"Discounts are not allowed on {LABELS[index]}" in text for _, text in state["_flashes"])
    assert scalar(course_web, "SELECT total_amount FROM invoices WHERE id=1") == 10000


@pytest.mark.parametrize(("field", "submitted", "message"), [
    ("item_course_name[]", [COURSE, *DESCRIPTIONS[1:]], "Select the course again"),
    ("item_course_name[]", [DESCRIPTIONS[2]] * 3, "must match the course Fee Breakup"),
    ("item_course_id[]", ["2"], "Include all three Fee Breakup lines"),
    ("item_qty[]", ["1", "1", "2"], "quantity of 1"),
    ("item_course_id[]", ["8"] * 3, "Choose a course in this institute"),
])
def test_rejects_altered_or_cross_institute_fee_lines(course_web, field, submitted, message):
    form = invoice_form()
    form[field] = submitted
    response, messages = post_invoice(course_web, form)
    assert response.location == "/billing/invoice/new"
    assert any(message in text for _, text in messages)


def test_course_form_validation_and_scoped_blank_removal(course_web):
    form = {
        "course_name": "New synthetic course", "duration": "", "fee": "5000.01",
        "fee_course_code": "TEST - 103", "fee_registration": "1000.01",
        "fee_materials_vouchers": "500", "fee_tuition": "3500",
    }
    for tuition, message in [
        ("-1", "non-negative"), ("3500.001", "two decimal places"),
        ("3400", "must add up"), ("", "all three"),
    ]:
        response = course_web.client.post("/billing/course/new", data={**form, "fee_tuition": tuition})
        assert response.status_code == 400 and message in response.text
    response = course_web.client.post("/billing/course/new", data=form)
    assert response.status_code == 302
    course_id = scalar(course_web, "SELECT id FROM courses WHERE course_name='New synthetic course'")
    page = course_web.client.get(f"/billing/course/{course_id}/edit")
    assert 'value="1000.01"' in page.text and 'value="TEST - 103"' in page.text
    blank = {key: ("" if key.startswith("fee_") else value) for key, value in form.items()}
    assert course_web.client.post(f"/billing/course/{course_id}/edit", data=blank).status_code == 302
    assert scalar(course_web, "SELECT COUNT(*) FROM course_fee_components WHERE course_id=?", (course_id,)) == 0
    response = course_web.client.post("/billing/course/8/edit", data=blank)
    assert response.status_code == 302
    assert scalar(course_web, "SELECT COUNT(*) FROM course_fee_components WHERE institute_id=8") == 3
    assert course_web.client.get("/billing/student/8/enrollment-agreement/8").status_code == 404


@pytest.fixture
def profile_web(course_web, monkeypatch):
    with closing(course_web.connect()) as conn:
        if hasattr(conn, "_conn"):
            pytest.skip("The full student profile test uses the SQLite application initializer.")
        conn.execute("DROP TABLE lms_student_program_access")
        conn.execute("DROP TABLE lms_course_program_map")
        conn.execute("DROP TABLE lms_programs")
        conn.execute("ALTER TABLE institute_memberships ADD COLUMN created_at TEXT")
        conn.execute("ALTER TABLE institute_memberships ADD COLUMN updated_at TEXT")
        # The pre-existing SQLite initializer backfills this table before its CREATE.
        init_source = (ROOT / "db.py").read_text(encoding="utf-8")
        match = re.search(r"CREATE TABLE IF NOT EXISTS lms_assignment_submissions \(.*?\n    \"\"\"", init_source, re.S)
        conn.execute(match[0].removesuffix('\n    """'))
    monkeypatch.setattr(db, "get_conn", course_web.connect)
    db.init_db()
    return course_web


def test_student_profile_renders_fee_lines_and_invoice_totals(profile_web):
    invoice_id = create_invoice(profile_web, invoice_form())
    page = profile_web.client.get("/billing/student/1")
    assert page.status_code == 200
    assert f"/billing/invoice/{invoice_id}" in page.text
    assert "4,749.75" in page.text and "3,249.75" in page.text
    assert "3 tracked courses" in page.text
    for label in LABELS:
        assert label.replace("&", "&amp;") in page.text


def test_seed_preview_apply_repeat_and_refuse_drift(course_web):
    with closing(course_web.connect()) as conn:
        for number in range(22):
            conn.execute("""
                INSERT INTO courses (institute_id, course_name, fee, created_at, updated_at)
                VALUES (1, ?, 100, '2026-12-01', '2026-12-01')
            """, (f"Old synthetic course {number}",))
        conn.commit()
        old = [dict(row) for row in conn.execute("SELECT * FROM courses WHERE institute_id=1 ORDER BY id").fetchall()]
        initial = {"courses_to_insert": 13, "components_to_insert": 39}
        assert catalogue.seed(conn) == initial
        assert conn.execute("SELECT COUNT(*) AS n FROM courses WHERE institute_id=1").fetchone()["n"] == 22
        assert catalogue.seed(conn, apply=True) == initial
        conn.commit()
        assert catalogue.seed(conn, apply=True) == {"courses_to_insert": 0, "components_to_insert": 0}
        assert [dict(row) for row in conn.execute(
            "SELECT * FROM courses WHERE institute_id=1 AND course_name LIKE 'Old synthetic%' ORDER BY id"
        ).fetchall()] == old
        assert conn.execute("SELECT COUNT(*) AS n FROM course_fee_components WHERE institute_id=1").fetchone()["n"] == 39
        conn.execute("UPDATE course_fee_components SET amount=1 WHERE course_code='GIT - 302' AND component_key='tuition'")
        with pytest.raises(ValueError, match="differs from the catalogue"):
            catalogue.seed(conn, apply=True)
        conn.rollback()


def test_mysql_seed_checks_identity_before_locking_or_writing(monkeypatch):
    raw = MagicMock()
    cur = raw.cursor.return_value.__enter__.return_value
    expected_uuid = "00000000-0000-4000-8000-000000000001"
    run = Mock(return_value={"courses_to_insert": 13, "components_to_insert": 39})
    monkeypatch.setattr(catalogue, "_seed_rows", run)
    cur.fetchone.return_value = {"db": catalogue.DATABASE, "server_uuid": "unexpected"}
    with pytest.raises(ValueError, match="pinned target"):
        catalogue.transact(raw, expected_uuid, apply=True)
    run.assert_not_called()
    assert cur.execute.call_count == 2
    raw.commit.assert_not_called()

    cur.reset_mock()
    cur.fetchone.return_value = {"db": catalogue.DATABASE, "server_uuid": expected_uuid}
    assert catalogue.transact(raw, expected_uuid, apply=False)["courses_to_insert"] == 13
    assert [call.args[0] for call in cur.execute.call_args_list][-2:] == [
        "SET TRANSACTION READ ONLY", "START TRANSACTION",
    ]
    run.assert_called_once_with(cur, False, "%s")
    raw.commit.assert_not_called()


def test_invoice_form_uses_only_own_fee_options_and_expands_in_browser(course_web, tmp_path):
    if os.environ.get("ERP_RUN_BROWSER_TESTS") != "1":
        pytest.skip("Set ERP_RUN_BROWSER_TESTS=1 for the offline browser DOM check.")
    browser = shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("msedge")
    windows_edge = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
    if not browser and windows_edge.is_file():
        browser = str(windows_edge)
    if not browser:
        pytest.skip("A local Chromium or Edge executable is required for the DOM check.")
    page = course_web.client.get("/billing/invoice/new")
    assert page.status_code == 200
    assert "FOREIGN-CODE" not in page.text and "Foreign" not in page.text
    # The form script runs offline with a native select standing in for TomSelect.
    html = re.sub(r"<script\b[^>]*\bsrc=[^>]*>\s*</script>", "", page.text)
    html = """
        <meta charset="utf-8"><script>
        class TomSelect {
          constructor(select, config) {
            if (typeof select === 'string') select = document.querySelector(select);
            this.select = select;
            this.change = config.onChange;
            select.addEventListener('change', this.change);
            select.tomselect = this;
          }
          destroy() {
            this.select.removeEventListener('change', this.change);
            delete this.select.tomselect;
          }
        }
        </script>
    """ + html + """
        <script>
        window.addEventListener('load', () => queueMicrotask(() => {
          const select = document.querySelector('.course-select');
          select.value = '2';
          select.dispatchEvent(new Event('change'));
          const rows = [...document.querySelectorAll('.item-row')];
          const values = rows.map(row => ({
            id: row.querySelector('.course-select').value,
            description: row.querySelector('[name="item_course_name[]"]').value,
            disabled: row.querySelector('.discount-value').disabled,
            rate: row.querySelector('.item-rate').value
          }));
          rows[2].querySelector('.discount-value').value = '250.25';
          calculateInvoiceTotals();
          const result = document.createElement('pre');
          result.id = 'fee-test-result';
          result.textContent = JSON.stringify({values, total: document.querySelector('#summary_total').innerText});
          document.body.append(result);
        }));
        </script>
    """
    file = tmp_path / "invoice.html"
    file.write_text(html, encoding="utf-8")
    result = subprocess.run(
        [browser, "--headless", "--disable-gpu", "--no-first-run", "--disable-background-networking",
         f"--user-data-dir={tmp_path / 'browser'}", "--dump-dom", file.as_uri()],
        capture_output=True, encoding="utf-8", errors="replace", timeout=45,
    )
    assert result.returncode == 0, result.stderr
    match = re.search(r'<pre id="fee-test-result">(.*?)</pre>', result.stdout)
    assert match, result.stderr
    observed = json.loads(unescape(match[1]))
    assert observed["values"] == [
        dict(id="2", description=description, disabled=index < 2, rate=f"{AMOUNTS[index]:.2f}")
        for index, description in enumerate(DESCRIPTIONS)
    ]
    assert observed["total"] == "4749.75"
