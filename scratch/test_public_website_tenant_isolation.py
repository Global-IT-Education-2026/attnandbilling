"""Run the public website regression using a disposable SQLite database."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from flask import Flask, session, url_for
from flask_wtf.csrf import generate_csrf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import db
from extensions import csrf
from modules.certificates import certificates_bp
from modules.core.routes import core_bp
from modules.students import students_bp
from modules.website import website_bp
from services import tenant_context

INSTITUTES = (1, 2, 3, 5)


def make_app():
    app = Flask(__name__, template_folder=str(ROOT / "templates"),
                static_folder=str(ROOT / "static"))
    app.config.update(TESTING=True, SECRET_KEY="website-regression-only",
                      TENANT_RESOLUTION_MODE="strict")
    for blueprint in (core_bp, students_bp, certificates_bp, website_bp):
        app.register_blueprint(blueprint)
    csrf.init_app(app)
    tenant_context.init_tenant_context(app)
    app.jinja_env.globals["storage_url"] = lambda path: f"/media/{path}"

    @app.context_processor
    def company_profile():
        return {"company": db.get_company_profile()}

    return app


def seed(conn):
    conn.executescript("""
        CREATE TABLE institutes (id INTEGER PRIMARY KEY, name TEXT, short_name TEXT,
            slug TEXT, status TEXT, timezone TEXT, locale TEXT, currency_code TEXT);
        CREATE TABLE institute_domains (institute_id INTEGER, hostname TEXT, status TEXT);
        CREATE TABLE institute_branding (institute_id INTEGER PRIMARY KEY, display_name TEXT,
            short_name TEXT, tagline TEXT, address TEXT, phone TEXT, email TEXT, website TEXT,
            logo_path TEXT, favicon_path TEXT, primary_color TEXT, secondary_color TEXT,
            registration_number TEXT, updated_at TEXT);
        CREATE TABLE courses (id INTEGER PRIMARY KEY, institute_id INTEGER, course_slug TEXT,
            is_active INTEGER, show_on_website INTEGER);
        INSERT INTO courses VALUES (1, 1, 'dfc', 1, 1), (2, 2, 'ccba', 1, 1),
            (3, 2, 'dfc', 1, 0), (4, 3, 'dfc', 0, 1);
    """)
    for institute in INSTITUTES:
        conn.execute("INSERT INTO institutes VALUES (?, ?, ?, ?, 'active', 'UTC', 'en', 'INR')",
                     (institute, f"Institute {institute}", f"I{institute}", f"i{institute}"))
        conn.execute("INSERT INTO institute_domains VALUES (?, ?, 'active')",
                     (institute, f"i{institute}.example.test"))
        conn.execute("""
            INSERT INTO institute_branding
            (institute_id, display_name, tagline, address, phone, email, website, logo_path)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (institute, *branding(institute)))
    conn.commit()


def branding(institute):
    return (f"Brand {institute}", f"Tagline {institute}", f"Address {institute}",
            f"+91000000000{institute}", f"help{institute}@example.test",
            f"https://courses{institute}.example.test", f"logo-{institute}.png")


def check_gateway(app, connect):
    client = app.test_client()
    for institute in (*INSTITUTES, 1):
        host = f"https://i{institute}.example.test"
        response = client.get("/", base_url=host)
        assert response.status_code == 200
        page = response.get_data(as_text=True)
        for own in branding(institute):
            assert own in page, own
        for other in set(INSTITUTES) - {institute}:
            for foreign in branding(other):
                assert foreign not in page, foreign
        for endpoint in ('students.login', 'certificates.verify_certificate', 'core.login'):
            with app.test_request_context(base_url=host):
                assert f'href="{url_for(endpoint)}"' in page
        assert f'href="{branding(institute)[5]}"' in page
        assert "Course Enquiries? Visit Our Website" in page
        assert "<form" not in page and "#enquire" not in page and "Enquire Now" not in page

    for institute in INSTITUTES:
        host = f"https://i{institute}.example.test"
        expected = 200 if institute == 1 else 404
        assert client.get("/courses/dfc", base_url=host).status_code == expected
        response = client.get("/courses/ccba", base_url=host)
        if institute == 2:
            assert response.status_code == 200
            course = response.get_data(as_text=True)
            assert 'href="/#contact"' in course and branding(2)[5] in course
            assert branding(2)[3] in course and "9071717161" not in course
            assert "Global IT Education" not in course and "#enquire" not in course
        else:
            assert response.status_code == 404

    # CSRF remains active. With a valid token, a stale form redirects without
    # needing a connection from the website route (or a leads table).
    host = "https://i5.example.test"
    assert client.post("/enquire", base_url=host).status_code == 400
    with app.test_request_context(base_url=host):
        token = generate_csrf()
        session_token = session["csrf_token"]
    with client.session_transaction(base_url=host) as state:
        state["csrf_token"] = session_token
    with patch("modules.website.routes.get_conn", side_effect=AssertionError("Unexpected DB access")):
        response = client.post("/enquire", base_url=host, headers={"Referer": f"{host}/"},
                               data={"csrf_token": token, "name": "Old form", "phone": "9876543210"})
        assert response.status_code == 303 and response.headers["Location"] == "/"

    with closing(connect()) as conn:
        conn.execute("""UPDATE institute_branding SET phone = '  ', email = NULL,
                     address = '', logo_path = NULL WHERE institute_id = 5""")
        conn.commit()
        for unsafe in ("", "javascript:alert(1)", "//example.test", "https://", "https://[bad"):
            conn.execute("UPDATE institute_branding SET website = ? WHERE institute_id = 5", (unsafe,))
            conn.commit()
            db.clear_company_cache(5)
            page = client.get("/", base_url=host).get_data(as_text=True)
            assert "Course Enquiries? Visit Our Website" not in page
            assert 'id="contact"' not in page
            assert 'src="/static/favicon-neutral.svg"' in page

        conn.execute("UPDATE institute_branding SET website = ' http://courses5.example.test ' WHERE institute_id = 5")
        conn.commit()
        db.clear_company_cache(5)
        page = client.get("/", base_url=host).get_data(as_text=True)
        assert 'href="http://courses5.example.test"' in page and "Institute Contact" not in page


def main():
    with TemporaryDirectory() as directory:
        def connect():
            conn = sqlite3.connect(Path(directory) / "website.db")
            conn.row_factory = sqlite3.Row
            return conn

        with closing(connect()) as conn:
            seed(conn)
        app = make_app()
        db.clear_company_cache()
        tenant_context.clear_tenant_cache()
        with (
            patch.object(db, "get_conn", connect),
            patch.object(tenant_context, "get_conn", connect),
            patch("modules.website.routes.get_conn", connect),
        ):
            check_gateway(app, connect)

    print("Public website tenant-isolation regression checks passed.")


if __name__ == "__main__":
    main()
