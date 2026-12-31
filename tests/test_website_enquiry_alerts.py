"""Verify the staff-facing website signal with disposable dashboard data."""
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from flask import Flask, request
from jinja2 import ChoiceLoader, DictLoader
import pytest

from modules.core.routes import core_bp
from modules.leads.routes import leads_bp
from scratch.test_dashboard_tenant_isolation import connect, seed
from services import tenant_context
from services.website_enquiries import IST

EMPTY = {'count': 0, 'latest_id': 0, 'oldest_minutes': 0}
HTML_DIR = Path(__file__).resolve().parents[1] / 'templates'
PRIVATE = ('Synthetic Enquirer', '6000000000', 'test@example.invalid', 'private message')


@pytest.fixture
def alerts_app(tmp_path, monkeypatch):
    path = str(tmp_path / 'alerts.db')
    seed(path)
    with closing(connect(path)) as conn:
        conn.executescript("""
            DELETE FROM leads;
            ALTER TABLE leads ADD lead_source TEXT;
            ALTER TABLE leads ADD followup_count INTEGER;
            ALTER TABLE leads ADD email TEXT;
            ALTER TABLE leads ADD notes TEXT;
            ALTER TABLE users ADD role TEXT;
            ALTER TABLE users ADD branch_id INTEGER;
            ALTER TABLE users ADD can_view_all_branches INTEGER;
            ALTER TABLE users ADD is_active INTEGER;
            UPDATE users SET role='admin', branch_id=1, can_view_all_branches=1, is_active=1;
            INSERT INTO users VALUES (2,2,'Other Admin','admin',1,1,1);
            INSERT INTO users VALUES (10,1,'Assigned Staff','staff',1,1,1);
            CREATE TABLE institute_memberships (
                institute_id INTEGER, user_id INTEGER, membership_role TEXT, is_active INTEGER
            );
            INSERT INTO institute_memberships VALUES
                (1,1,'institute_admin',1), (2,2,'institute_admin',1), (1,10,'staff',1);
            CREATE TABLE lms_final_exam_applications (institute_id INTEGER, status TEXT);
            CREATE TABLE student_profile_update_requests (institute_id INTEGER, student_id INTEGER, status TEXT);
            CREATE TABLE reminder_logs (institute_id INTEGER, installment_id INTEGER, status TEXT);
        """)
        now = datetime.now(IST).replace(microsecond=0)
        for lead in (
            (20, 1, 10, 'Website', 'New Lead', 'active', 0, None, 18),
            (21, 1, 1, 'Website', 'New Lead', 'active', 0, 0, 4),
            (22, 1, 10, 'Website', 'New Lead', 'active', 0, 1, 99),
            (23, 1, 10, 'Website', 'Contacted', 'active', 0, 0, 99),
            (24, 1, 10, 'Referral', 'New Lead', 'active', 0, 0, 99),
            (25, 1, 10, 'Website', 'New Lead', 'active', 1, 0, 99),
            (26, 1, 10, 'Website', 'New Lead', 'lost', 0, 0, 99),
            (27, 2, 2, 'Website', 'New Lead', 'active', 0, 0, 6),
        ):
            stamp = (now - timedelta(minutes=lead[-1], seconds=10)).isoformat()
            if lead[0] == 21:
                stamp = datetime.fromisoformat(stamp).astimezone().replace(tzinfo=None).isoformat(sep=' ')
            conn.execute("""INSERT INTO leads
                (id,institute_id,assigned_to_id,lead_source,stage,status,is_deleted,followup_count,
                 created_at,name,phone,email,notes)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", (*lead[:-1], stamp, *PRIVATE))
        conn.commit()

    app = Flask(__name__, template_folder=str(HTML_DIR))
    app.config.update(TESTING=True, SECRET_KEY='disposable-test-key')
    app.register_blueprint(core_bp)
    app.register_blueprint(leads_bp, url_prefix='/leads')
    app.jinja_loader = ChoiceLoader([
        DictLoader({'base.html': '{% block content %}{% endblock %}'}), app.jinja_loader,
    ])
    app.url_build_error_handlers.append(lambda error, endpoint, values: '/' + endpoint)
    monkeypatch.setattr('modules.core.routes.get_conn', lambda: connect(path))
    monkeypatch.setattr('modules.leads.routes.get_conn', lambda: connect(path))
    monkeypatch.setattr(tenant_context, 'get_current_tenant', lambda: SimpleNamespace(
        institute_id=int(request.headers['X-Test-Institute']), resolution_source='domain',
    ))
    return app, path


def client_for(app, institute_id, user_id, role='admin'):
    client = app.test_client()
    client.environ_base['HTTP_X_TEST_INSTITUTE'] = str(institute_id)
    with client.session_transaction() as session:
        session.update(user_id=user_id, institute_id=institute_id, role=role, full_name='Test User')
    return client


def test_badges_use_fresh_tenant_and_assignment_scope(alerts_app):
    app, path = alerts_app
    admin = client_for(app, 1, 1)
    staff = client_for(app, 1, 10, 'staff')
    other = client_for(app, 2, 2)
    for client, count, latest, age in ((admin, 2, 21, 18), (staff, 1, 20, 18), (other, 1, 27, 6)):
        response = client.get('/api/sidebar-badges')
        assert response.status_code == 200
        assert response.cache_control.no_store
        assert response.json['website_enquiries'] == {'count': count, 'latest_id': latest, 'oldest_minutes': age}
        assert all(type(value) is int for value in response.json['website_enquiries'].values())
        assert not any(value in response.get_data(as_text=True) for value in PRIVATE)

    with closing(connect(path)) as conn:
        conn.execute('UPDATE leads SET followup_count=1 WHERE id=20')
        conn.execute("UPDATE leads SET stage='Contacted' WHERE id=21")
        conn.execute('UPDATE institute_memberships SET is_active=0 WHERE user_id=2')
        conn.commit()
    for client in (admin, staff, other):
        assert client.get('/api/sidebar-badges').json['website_enquiries'] == EMPTY


def test_dashboard_banner_and_filtered_link(alerts_app):
    app, path = alerts_app
    admin = client_for(app, 1, 1)
    other = client_for(app, 2, 2)
    html = admin.get('/dashboard').get_data(as_text=True)
    assert '2 new website enquiries waiting for follow-up (18m old)' in html
    assert 'alert-danger d-flex' in html
    assert '1 new website enquiry waiting for follow-up (6m old)' in other.get('/dashboard').get_data(as_text=True)

    link = '/leads/?source=Website&stage=New+Lead'
    assert link.replace('&', '&amp;') in html
    redirect = admin.get(link)
    assert redirect.status_code == 302
    location = urlsplit(redirect.location)
    assert location.path == '/leads/list'
    assert parse_qs(location.query) == {'source': ['Website'], 'stage': ['New Lead'], 'status_filter': ['active']}

    with closing(connect(path)) as conn:
        conn.execute('UPDATE leads SET followup_count=1 WHERE institute_id=1')
        conn.commit()
    html = admin.get('/dashboard').get_data(as_text=True)
    assert link.replace('&', '&amp;') + '" hidden>' in html
    assert 'waiting for follow-up' not in html
