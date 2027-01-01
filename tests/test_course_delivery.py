"""Course delivery pages through the full app, with a disposable database and invented data."""
from contextlib import closing
from datetime import date
from importlib.util import module_from_spec, spec_from_file_location
from io import BytesIO
import json
from pathlib import Path
import re
import stat
import sys
import zipfile

from flask.testing import FlaskClient
import pytest

import db
from modules.course_delivery import package as packages, service
from modules.course_delivery.package import CoursePackage, PackageError, clean_html, has_forbidden_word
from modules.notifications import database as notification_db

ROOT = Path(__file__).resolve().parents[1]
_spec = spec_from_file_location('course_delivery_demo', ROOT / 'scripts' / 'course_delivery_demo.py')
demo = module_from_spec(_spec)
_spec.loader.exec_module(demo)

DAY = '/course-delivery/batch/{}/course/1/day/{}'
STUDENT = '/student/course-days/1'


# ---------------------------------------------------------------- package checks

def package(**changes):
    files = demo.sample_files(1)
    for path, data in changes.pop('files', {}).items():
        files[path] = data
    files['package.json']['days'][0].update(changes)
    return files


def one_file(path, name=None, opens='with_day', **more):
    return [{'path': path, 'name': name or path.rsplit('/', 1)[-1], 'opens': opens, **more}]


def refuse(data, message):
    with pytest.raises(PackageError, match=message):
        CoursePackage(data if isinstance(data, bytes) else demo.build_package(data))


def test_sample_package_is_accepted():
    checked = CoursePackage(demo.build_package(demo.sample_files()))
    assert [day['number'] for day in checked.days] == [1, 2, 3]
    assert checked.warnings == []
    assert [(f['opens'], f['when']) for f in checked.days[0]['files']] == [
        ('with_day', ''), ('by_trainer', 'When the register is finished'), ('by_trainer', 'At the start of Hour 2')]


@pytest.mark.parametrize('path', ['../evil.html', '/evil.html', 'a/../../evil.html', 'C:/evil.html', 'a//b.html'])
def test_unsafe_paths_are_refused(path):
    refuse(package(files={path: '<p>x</p>'}), 'unsafe path')
    refuse(package(notes=path), 'unsafe path')


def test_backslash_and_link_and_duplicate_are_refused():
    def raw(change):
        buffer = BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            for name, data in demo.sample_files(1).items():
                archive.writestr(name, json.dumps(data) if name == 'package.json' else data)
            change(archive)
        return buffer.getvalue()

    data = raw(lambda archive: archive.writestr('aXXevil.html', 'x')).replace(b'aXXevil.html', b'..\\evil.html')
    refuse(data, 'unsafe path')
    link = zipfile.ZipInfo('link.html')
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    refuse(raw(lambda archive: archive.writestr(link, '/etc/passwd')), 'link')
    refuse(raw(lambda archive: archive.writestr('Student/day-01.html', 'x')), 'same name twice')


def test_missing_file_and_bad_types_are_refused():
    refuse(package(files=demo.sample_files(1), notes='student/none.html'), 'missing')
    files = demo.sample_files(1)
    files['downloads/a.exe'] = b'x'
    files['package.json']['days'][0]['files'] = one_file('downloads/a.exe')
    refuse(files, 'type is not allowed')
    files = demo.sample_files(1)
    files['downloads/none.pdf'] = b'x'
    files['package.json']['days'][0]['files'] = one_file('downloads/gone.pdf')
    refuse(files, 'missing')
    refuse(b'not a zip', 'not a readable zip')


@pytest.mark.parametrize('name', ['Trainer_Guide.pdf', 'Final-Exam.pdf', 'Answer Key.pdf', 'answer.key.pdf', 'KEY.pdf'])
def test_forbidden_names_are_refused(name):
    files = demo.sample_files(1)
    files['downloads/plain.pdf'] = b'x'
    files['package.json']['days'][0]['files'] = one_file('downloads/plain.pdf', name)
    refuse(files, 'not for students')
    inner = demo.make_zip({f'Folder/{name}': b'x'})
    for data in (inner, demo.make_zip({'more.zip': inner})):
        files['downloads/pack.zip'] = data
        files['package.json']['days'][0]['files'] = one_file('downloads/pack.zip')
        refuse(files, 'not for students')


def test_allowed_names_and_program_files_inside_zip():
    assert not any(map(has_forbidden_word, ['Keying_Template.xlsx', 'Example.pdf', 'Keyboard.pdf', 'Retrainer.pdf']))
    files = demo.sample_files(1)
    files['downloads/pack.zip'] = demo.make_zip({'run.bat': b'x'})
    files['package.json']['days'][0]['files'] = one_file('downloads/pack.zip')
    refuse(files, 'program file')
    files['downloads/pack.zip'] = demo.make_zip({'my_site/static/app.js': b'let total = 0;'})
    assert CoursePackage(demo.build_package(files)).days[0]['files']


def test_opens_and_when_rules():
    files = demo.sample_files(1)
    day = files['package.json']['days'][0]
    day['files'] = one_file('downloads/Check_1.pdf', opens='after_hour_1')
    assert CoursePackage(demo.build_package(files)).days[0]['files'][0]['opens'] == 'by_trainer'
    day['files'] = one_file('downloads/Check_1.pdf', opens='by_trainer')
    refuse(files, '"when"')
    day['files'] = one_file('downloads/Check_1.pdf', opens='always')
    refuse(files, 'with_day or by_trainer')
    day['files'] = []
    del day['book_page']
    checked = CoursePackage(demo.build_package(files)).days[0]
    assert checked['files'] == [] and checked['book_page'] is None


def test_size_limits(monkeypatch):
    data = demo.build_package(demo.sample_files(1))
    monkeypatch.setattr(packages, 'MAX_UNPACKED_BYTES', 100)
    refuse(data, 'too large after unpacking')
    monkeypatch.setattr(packages, 'MAX_PACKAGE_BYTES', 100)
    refuse(data, 'larger than')


def test_html_allow_list():
    dirty = ('<h1>Big</h1><h2 onclick="x()">Title</h2><script>steal()</script><style>p{}</style>'
             '<p class="check">ok</p><p class="other">no</p><div class="scroll">d</div><ol start="4"><li>x</li></ol>'
             '<a href="javascript:bad()">link</a><img src=x onerror=bad()><iframe src="//x"></iframe>'
             '<table><tr><td style="text-align:right;position:fixed">1</td></tr></table><p style="text-align:right">2</p><!-- secret -->')
    clean = clean_html(dirty)
    for bad in ('script', 'steal', 'onclick', 'onerror', 'href', '<img', 'iframe', 'position', 'other', 'secret', 'p{}', '<h1'):
        assert bad not in clean
    for good in ('<p class="check">', '<div class="scroll">', '<ol start="4">', 'text-align:right', '<h2>Title</h2>'):
        assert good in clean
    assert clean.count('text-align') == 1
    assert 'script' not in clean_html('<p>a</p><script>unfinished')


# ---------------------------------------------------------------- the pages

@pytest.fixture
def site(tmp_path, monkeypatch):
    previous = notification_db._engine
    demo.isolate(tmp_path, monkeypatch.setattr)
    monkeypatch.setitem(sys.modules, 'course_delivery_test_app', None)
    app = demo.load_app('course_delivery_test_app')
    app.config['TESTING'] = True
    demo.seed()
    yield Site(app)
    if notification_db._engine is not None and notification_db._engine is not previous:
        notification_db._engine.dispose()


class Browser(FlaskClient):
    def open(self, *args, **kwargs):
        kwargs.setdefault('base_url', self.origin)
        return super().open(*args, **kwargs)


class Site:
    def __init__(self, app):
        self.app = app

    def client(self, student=None, staff=None, host=demo.HOST):
        client = Browser(self.app, self.app.response_class, use_cookies=True)
        client.origin = f'http://{host}'
        path, field, name = (('/student/login', 'student_code', demo.STUDENTS.get(student)) if student
                             else ('/login', 'username', demo.STAFF.get(staff)))
        if name:
            response = post(client, path, {field: name, 'password': demo.PASSWORD})
            assert response.status_code == 302 and 'login' not in response.location, response.location
        return client

    def imported(self, files=None, program=1, staff=31, host=demo.HOST):
        admin = self.client(staff=staff, host=host)
        response = upload(admin, files or demo.sample_files(), program)
        assert response.status_code == 302, response.text
        assert post(admin, response.location + '/confirm').status_code == 302
        return admin

    def rows(self, sql, *params):
        with closing(db.get_conn()) as conn:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

    def run(self, sql, *params):
        with closing(db.get_conn()) as conn:
            conn.execute(sql, params)
            conn.commit()

    def file_id(self, name):
        return self.rows('SELECT id FROM course_delivery_files WHERE file_name = ? AND is_active = 1', name)[0]['id']


def token(client):
    for path in ('/student/login', '/login', '/student/change-password', '/course-delivery'):
        found = re.search(r'name="csrf-token" content="([^"]+)"|name="csrf_token"[^>]*value="([^"]+)"', client.get(path).text)
        if found:
            return found[1] or found[2]
    raise AssertionError('no CSRF token')


def post(client, path, data=None, **kwargs):
    return client.post(path, data={**(data or {}), 'csrf_token': token(client)}, **kwargs)


def upload(client, files, program=1):
    data = files if isinstance(files, bytes) else demo.build_package(files)
    return post(client, '/course-delivery/import', {'program_id': program, 'package': (BytesIO(data), 'course.zip')},
                content_type='multipart/form-data')


def switch(client, action, batch=1, day=1, file_id=None):
    return post(client, f'{DAY.format(batch, day)}/{action}', {'file_id': file_id} if file_id else None)


def test_closed_day_shows_title_only_and_typed_url_is_404(site):
    site.imported()
    student = site.client(student=1)
    page = student.get(STUDENT)
    assert page.status_code == 200 and 'Day 2: Demo day 2' in page.text
    assert 'STUDENT-NOTES' not in page.text and 'Practice_1' not in page.text and f'{STUDENT}/day/' not in page.text
    assert student.get(f'{STUDENT}/day/1').status_code == 404
    assert student.get(f'{STUDENT}/day/99').status_code == 404
    assert student.get(f'{STUDENT}/reference').status_code == 404
    assert student.get(f'{STUDENT}/file/{site.file_id("Practice_1.zip")}').status_code == 404


def test_open_day_notes_files_watermark_and_download(site):
    site.imported()
    trainer, student = site.client(staff=32), site.client(student=1)
    assert switch(trainer, 'open').status_code == 302
    page = student.get(f'{STUDENT}/day/1')
    assert page.status_code == 200 and 'STUDENT-NOTES-1' in page.text and 'page 7' in page.text
    assert 'Extract All' in page.text and 'Asha%20Sample' in page.text and 'DEMO-001' in page.text
    assert page.headers['Cache-Control'] == 'private, no-store'
    for private in ('MYNOTES', 'ANSWERS', 'CLASS-1', 'TRAINER-REFERENCE'):
        assert private not in page.text
    assert student.get(f'{STUDENT}/reference').status_code == 200
    assert student.get(f'{STUDENT}/day/2').status_code == 404
    file = student.get(f'{STUDENT}/file/{site.file_id("Practice_1.zip")}')
    assert file.status_code == 200 and file.headers['Content-Disposition'].startswith('attachment')
    assert zipfile.ZipFile(BytesIO(file.data)).namelist()
    logged = site.rows('SELECT * FROM course_delivery_downloads')
    assert [(r['student_id'], r['batch_id'], r['file_name']) for r in logged] == [(1, 1, 'Practice_1.zip')]


def test_each_by_trainer_file_has_its_own_state_for_each_batch(site):
    site.imported()
    trainer, other_trainer = site.client(staff=32), site.client(staff=33)
    student, other = site.client(student=1), site.client(student=2)
    check, extra = site.file_id('Check_1.pdf'), site.file_id('Extra_1.xlsx')
    switch(trainer, 'open', file_id=check)  # refused: the day is still closed
    assert site.rows('SELECT * FROM course_delivery_openings') == []
    switch(trainer, 'open')
    switch(other_trainer, 'open', batch=2)
    page = student.get(f'{STUDENT}/day/1').text
    assert 'Practice_1.zip' in page
    for hidden in ('Check_1', 'Extra_1', 'register is finished', 'start of Hour 2'):
        assert hidden not in page
    assert student.get(f'{STUDENT}/file/{check}').status_code == 404
    board = trainer.get(DAY.format(1, 1)).text
    assert 'When the register is finished' in board and 'At the start of Hour 2' in board

    switch(trainer, 'open', file_id=check)
    page = student.get(f'{STUDENT}/day/1').text
    assert 'Check_1.pdf' in page and 'Extra_1' not in page and 'register is finished' not in page
    assert student.get(f'{STUDENT}/file/{check}').status_code == 200
    assert student.get(f'{STUDENT}/file/{extra}').status_code == 404
    assert 'Check_1' not in other.get(f'{STUDENT}/day/1').text
    assert other.get(f'{STUDENT}/file/{check}').status_code == 404

    switch(trainer, 'close', file_id=check)
    assert student.get(f'{STUDENT}/file/{check}').status_code == 404
    assert student.get(f'{STUDENT}/day/1').status_code == 200


def test_closing_a_day_closes_its_files_and_keeps_history(site):
    site.imported()
    trainer, student = site.client(staff=32), site.client(student=1)
    check = site.file_id('Check_1.pdf')
    switch(trainer, 'open')
    switch(trainer, 'open')  # a second click makes no second opening
    switch(trainer, 'open', file_id=check)
    switch(trainer, 'close')
    assert student.get(f'{STUDENT}/day/1').status_code == 404
    assert student.get(f'{STUDENT}/file/{check}').status_code == 404
    history = site.rows('SELECT * FROM course_delivery_openings')
    assert len(history) == 2 and all(r['is_live'] is None and r['opened_by'] == r['closed_by'] == 32 and r['closed_at'] for r in history)
    switch(trainer, 'open')
    assert student.get(f'{STUDENT}/day/1').status_code == 200
    assert student.get(f'{STUDENT}/file/{check}').status_code == 404
    assert len(site.rows('SELECT * FROM course_delivery_openings')) == 3


def test_day_without_files_or_book_page(site):
    files = demo.sample_files(1)
    files['package.json']['days'][0]['files'] = []
    del files['package.json']['days'][0]['book_page']
    site.imported(files)
    trainer = site.client(staff=32)
    switch(trainer, 'open')
    page = site.client(student=1).get(f'{STUDENT}/day/1')
    assert page.status_code == 200 and 'Practice files' not in page.text and 'Printed book' not in page.text
    assert trainer.get(DAY.format(1, 1)).status_code == 200


def test_login_batch_program_and_institute_limits(site):
    site.imported()
    site.imported(program=3, staff=34, host=demo.OTHER_HOST)
    switch(site.client(staff=32), 'open')
    file_id = site.rows("SELECT MIN(id) AS id FROM course_delivery_files WHERE file_name = 'Practice_1.zip'")[0]['id']
    paths = [f'{STUDENT}/day/1', f'{STUDENT}/file/{file_id}', f'{STUDENT}/reference']
    for path in paths:
        anonymous = site.client().get(path)
        assert anonymous.status_code == 302 and '/student/login' in anonymous.location
        assert site.client(student=2).get(path).status_code == 404     # another batch
        assert site.client(student=5).get(path).status_code == 404     # another program
        assert site.client(student=4, host=demo.OTHER_HOST).get(path).status_code == 404
        assert site.client(student=1).get(path).status_code == 200
    # A file of another course cannot be reached through the student's own course.
    foreign = site.rows("SELECT MAX(id) AS id FROM course_delivery_files WHERE file_name = 'Practice_1.zip'")[0]['id']
    assert foreign != file_id and site.client(student=1).get(f'{STUDENT}/file/{foreign}').status_code == 404


@pytest.mark.parametrize('change', [
    "UPDATE lms_student_program_access SET access_end_date = '2020-01-01' WHERE student_id = 1",
    "UPDATE student_batches SET status = 'dropped' WHERE student_id = 1",
    "UPDATE batches SET status = 'completed' WHERE id = 1",
    "UPDATE batches SET course_id = 2 WHERE id = 1",
    "UPDATE students SET portal_enabled = 0 WHERE id = 1",
    "UPDATE lms_programs SET is_active = 0 WHERE id = 1",
])
def test_lost_access_works_at_once(site, change):
    site.imported()
    switch(site.client(staff=32), 'open')
    student, file_id = site.client(student=1), site.file_id('Practice_1.zip')
    assert student.get(f'{STUDENT}/day/1').status_code == 200
    site.run(change)
    assert student.get(f'{STUDENT}/day/1').status_code == 404
    assert student.get(f'{STUDENT}/file/{file_id}').status_code == 404


def test_student_moved_to_another_batch(site):
    site.imported()
    switch(site.client(staff=32), 'open')
    student = site.client(student=1)
    site.run('UPDATE student_batches SET batch_id = 2 WHERE student_id = 1')
    assert student.get(f'{STUDENT}/day/1').status_code == 404
    switch(site.client(staff=33), 'open', batch=2, day=2)
    assert student.get(f'{STUDENT}/day/2').status_code == 200


def test_existing_fee_lock_timeout_and_password_rules_apply(site):
    site.imported()
    switch(site.client(staff=32), 'open')
    path = f'{STUDENT}/day/1'
    locked = site.client(student=3).get(path)
    assert locked.status_code == 302 and locked.location.endswith('/student/dashboard')
    student = site.client(student=1)
    with student.session_transaction(base_url=f'http://{demo.HOST}') as state:
        state['student_force_password_change'] = True
    assert student.get(path).location.endswith('/student/change-password')
    with student.session_transaction(base_url=f'http://{demo.HOST}') as state:
        state['student_force_password_change'] = False
        state['student_login_at'] = 1
    assert student.get(path).location.endswith('/student/login')


def test_student_and_visitor_cannot_use_staff_pages(site):
    site.imported()
    paths = ['/course-delivery', '/course-delivery/import', DAY.format(1, 1), DAY.format(1, 1) + '?tab=answers',
             DAY.format(1, 1) + '/class', '/course-delivery/batch/1/course/1/reference']
    student = site.client(student=1)
    for path in paths:
        assert student.get(path).status_code == 404
        assert site.client().get(path).location.endswith('/login')
    with student.session_transaction(base_url=f'http://{demo.HOST}') as state:
        state['user_id'] = 1  # no such staff account
    assert student.get(DAY.format(1, 1)).status_code == 404


def test_class_window_and_tabs_send_only_their_part(site):
    site.imported()
    trainer = site.client(staff=32)
    window = trainer.get(DAY.format(1, 1) + '/class')
    assert window.status_code == 200 and 'CLASS-1' in window.text
    for private in ('MYNOTES', 'ANSWERS', 'TRAINER-REFERENCE', 'STUDENT-NOTES', 'Check_1', 'register'):
        assert private not in window.text
    expected = {'show': 'CLASS-1', 'notes': 'MYNOTES-1', 'answers': 'ANSWERS-1', 'after': 'Mark attendance'}
    for tab, text in expected.items():
        page = trainer.get(DAY.format(1, 1) + f'?tab={tab}').text
        assert [value for value in expected.values() if value in page] == [text]
    assert 'Demo%20Trainer' in trainer.get(DAY.format(1, 1) + '?tab=answers').text
    assert 'TRAINER-REFERENCE' in trainer.get('/course-delivery/batch/1/course/1/reference').text
    seen = site.rows('SELECT user_id, section FROM course_delivery_trainer_views ORDER BY id')
    assert [(r['user_id'], r['section']) for r in seen] == [
        (32, 'notes'), (32, 'answers'), (32, 'answers'), (32, 'reference')]


def test_trainer_sees_only_allowed_batches(site):
    site.imported()
    trainer, admin = site.client(staff=32), site.client(staff=31)
    listed = trainer.get('/course-delivery').text
    assert 'Demo Morning' in listed and 'Demo No Trainer' in listed and 'Demo Evening' not in listed
    for path in (DAY.format(2, 1), DAY.format(2, 1) + '/class', '/course-delivery/batch/2/course/1/reference', DAY.format(4, 1),
                 DAY.format(5, 1), '/course-delivery/batch/2/course/1/file/1'):
        assert trainer.get(path).status_code == 404
    assert switch(trainer, 'open', batch=2).status_code == 404
    assert admin.get(DAY.format(2, 1)).status_code == 200
    assert admin.get(DAY.format(4, 1)).status_code == 404
    assert site.client(staff=33).get(DAY.format(3, 1)).status_code == 404  # no trainer, other branch
    site.run('UPDATE users SET is_active = 0 WHERE id = 32')
    assert trainer.get(DAY.format(1, 1)).status_code == 404


def test_post_needs_csrf_and_correct_file(site):
    site.imported()
    trainer = site.client(staff=32)
    assert trainer.post(DAY.format(1, 1) + '/open').status_code == 400
    assert site.rows('SELECT * FROM course_delivery_openings') == []
    for file_id in (site.file_id('Practice_1.zip'), site.file_id('Check_2.pdf'), 9999, 'x'):
        assert switch(trainer, 'open', file_id=file_id).status_code == 404
    assert switch(trainer, 'delete').status_code == 404


def test_import_is_admin_only_and_needs_confirmation(site):
    assert site.client(staff=32).get('/course-delivery/import').status_code == 404
    admin = site.client(staff=31)
    summary = upload(admin, demo.sample_files()).location
    page = admin.get(summary)
    assert 'Demo Office Course' in page.text and 'When the register is finished' in page.text
    assert site.rows('SELECT * FROM course_delivery_courses') == []
    assert site.client(staff=34, host=demo.OTHER_HOST).get(summary).status_code == 404
    post(admin, summary + '/cancel')
    assert site.rows('SELECT * FROM course_delivery_courses') == [] and admin.get(summary).status_code == 404
    refused = upload(admin, demo.sample_files(), program=3)  # a program of another institute
    assert refused.status_code == 200 and 'Choose a program' in refused.text
    refused = upload(admin, package(notes='student/none.html'))
    assert refused.status_code == 200 and 'missing' in refused.text
    assert len(site.rows('SELECT * FROM course_delivery_imports')) == 1


def test_script_in_html_is_removed_on_import(site):
    files = demo.sample_files(1)
    files['student/day-01.html'] += '<script>steal()</script>'
    admin = site.client(staff=31)
    summary = upload(admin, files).location
    assert 'removed &lt;script&gt;' in admin.get(summary).text
    post(admin, summary + '/confirm')
    assert 'steal' not in site.rows('SELECT notes_html FROM course_delivery_days')[0]['notes_html']


def stored_files(tmp_path):
    return [p for p in (tmp_path / 'uploads').rglob('*') if p.is_file()]


def test_import_again_replaces_content_and_keeps_openings(site, tmp_path):
    site.imported()
    trainer, student = site.client(staff=32), site.client(student=1)
    check = site.file_id('Check_1.pdf')
    for day in (1, 3):
        switch(trainer, 'open', day=day)
    switch(trainer, 'open', file_id=check)
    student.get(f'{STUDENT}/file/{check}')
    files = demo.sample_files(2)
    files['student/day-01.html'] = '<p>NEW-NOTES</p>'
    files['downloads/Check_1.pdf'] = b'new check sheet'
    site.imported(files)
    page = student.get(f'{STUDENT}/day/1').text
    assert 'NEW-NOTES' in page and 'STUDENT-NOTES-1' not in page
    assert site.file_id('Check_1.pdf') == check
    assert student.get(f'{STUDENT}/file/{check}').data == b'new check sheet'
    assert len(site.rows('SELECT * FROM course_delivery_downloads')) == 2
    assert student.get(f'{STUDENT}/day/3').status_code == 404
    assert len(stored_files(tmp_path)) == 6  # old files and both packages are gone
    site.imported()  # day 3 comes back closed
    assert student.get(f'{STUDENT}/day/3').status_code == 404
    assert student.get(f'{STUDENT}/day/1').status_code == 200


def test_failed_import_changes_nothing(site, tmp_path, monkeypatch):
    site.imported()
    before, files = site.rows('SELECT * FROM course_delivery_days'), sorted(stored_files(tmp_path))
    from modules.course_delivery import service
    from services.subscriptions import PlanLimitExceeded

    def fail(*args):
        raise PlanLimitExceeded('storage', 1, 1)
    monkeypatch.setattr(service, '_save', fail)
    admin = site.client(staff=31)
    summary = upload(admin, demo.sample_files(1)).location
    post(admin, summary + '/confirm')
    assert site.rows('SELECT * FROM course_delivery_days') == before
    assert set(files) < set(stored_files(tmp_path)) and len(stored_files(tmp_path)) == len(files) + 1
    assert admin.get(summary).status_code == 200  # it can be tried again


# ---------------------------------------------------------------- after the batch is completed

LAST_DATE = 'until <strong>31 January 2027</strong>'


@pytest.fixture
def today(monkeypatch):
    def set_today(month, day):
        monkeypatch.setattr(service, 'today_india', lambda: date(2027, month, day))
    set_today(1, 1)
    return set_today


def mark_batch(admin, status, end_date='2099-12-31'):
    """Save the real batch form, as staff do."""
    response = post(admin, '/attendance/batches/1/edit', {
        'batch_name': 'Demo Morning', 'course_id': 1, 'start_date': '2026-12-01', 'end_date': end_date,
        'start_time': '10:00', 'end_time': '12:00', 'trainer_id': 32, 'status': status})
    assert response.status_code == 302, response.text


def end_by_form(site, admin):
    mark_batch(admin, 'completed')


def end_by_date(page):
    def end(site, admin):
        site.run("UPDATE batches SET end_date = '2020-01-01' WHERE id = 1")
        assert admin.get(page).status_code == 200
        assert site.rows('SELECT status FROM student_batches WHERE student_id = 1') == [{'status': 'completed'}]
    return end


def statuses(client, *paths):
    return [client.get(path).status_code for path in paths]


@pytest.mark.parametrize('end', [end_by_form, end_by_date('/attendance/dashboard'), end_by_date('/attendance/batches')],
                         ids=['form', 'dashboard', 'list'])
def test_completed_batch_stays_open_for_30_days(site, today, end):
    admin = site.imported()
    trainer, student = site.client(staff=32), site.client(student=1)
    check, extra = site.file_id('Check_1.pdf'), site.file_id('Extra_1.xlsx')
    switch(trainer, 'open')
    switch(trainer, 'open', file_id=check)
    assert 'batch is completed' not in student.get(STUDENT).text
    end(site, admin)
    allowed = [f'{STUDENT}/day/1', f'{STUDENT}/file/{site.file_id("Practice_1.zip")}', f'{STUDENT}/file/{check}',
               f'{STUDENT}/reference']
    never_opened = [f'{STUDENT}/day/2', f'{STUDENT}/file/{extra}', f'{STUDENT}/file/{site.file_id("Practice_2.zip")}']
    for month, day in ((1, 1), (1, 31)):  # the day of completion, and day 30
        today(month, day)
        admin.get('/attendance/batches')  # a later visit does not move the date
        assert statuses(student, *allowed) == [200] * 4
        assert statuses(student, *never_opened) == [404] * 3
        assert LAST_DATE in student.get(STUDENT).text
    today(2, 1)  # day 31
    admin.get('/attendance/batches')
    assert statuses(student, *allowed, *never_opened) == [404] * 7
    page = student.get(STUDENT)
    assert page.status_code == 200 and 'batch is completed' not in page.text and f'{STUDENT}/day/' not in page.text
    assert trainer.get(DAY.format(1, 1)).status_code == 404


def test_editing_a_completed_batch_does_not_move_the_date(site, today):
    admin = site.imported()
    switch(site.client(staff=32), 'open')
    mark_batch(admin, 'completed')
    today(1, 20)
    mark_batch(admin, 'completed', end_date='2099-11-30')
    assert LAST_DATE in site.client(student=1).get(STUDENT).text


def test_batch_set_back_to_active_counts_again(site, today):
    admin = site.imported()
    trainer, student = site.client(staff=32), site.client(student=1)
    switch(trainer, 'open')
    mark_batch(admin, 'completed')
    today(1, 10)
    mark_batch(admin, 'active')
    today(6, 1)
    page = student.get(STUDENT).text
    assert 'batch is completed' not in page and student.get(f'{STUDENT}/day/1').status_code == 200
    assert switch(trainer, 'open', day=2).status_code == 302
    mark_batch(admin, 'completed')
    assert 'until <strong>1 July 2027</strong>' in student.get(STUDENT).text
    today(7, 1)
    assert statuses(student, f'{STUDENT}/day/1', f'{STUDENT}/day/2') == [200, 200]
    today(7, 2)
    assert student.get(f'{STUDENT}/day/1').status_code == 404


def test_old_completed_batch_without_a_date_stays_closed(site, today):
    site.run("UPDATE batches SET status = 'completed' WHERE id = 1")
    admin = site.imported()
    admin.get('/attendance/batches')
    assert site.rows('SELECT * FROM course_delivery_batch_ends') == []
    student = site.client(student=1)
    assert student.get(f'{STUDENT}/day/1').status_code == 404
    assert 'batch is completed' not in student.get(STUDENT).text


def test_cancelled_batch_and_students_who_left_have_no_30_days(site, today):
    admin = site.imported()
    switch(site.client(staff=32), 'open')
    day = f'{STUDENT}/day/1'
    # Student 2 was moved out of this batch before it ended, student 5 joins after it ended.
    site.run("""INSERT INTO student_batches (student_id, batch_id, joined_on, status, created_at, updated_at)
                VALUES (2, 1, '2026-12-01', 'completed', '2026-12-01', '2026-12-15T10:00:00')""")
    end_by_date('/attendance/batches')(site, admin)
    site.run("""INSERT INTO student_batches (student_id, batch_id, joined_on, status, created_at)
                VALUES (5, 1, '2027-01-02', 'active', '2027-01-02')""")
    site.run("INSERT INTO lms_student_program_access (student_id, program_id, created_at) VALUES (5, 1, '2027-01-02')")
    admin.get('/attendance/batches')
    assert [site.client(student=number).get(day).status_code for number in (1, 2, 5)] == [200, 404, 404]
    locked = site.client(student=3).get(day)
    assert locked.status_code != 200 and 'STUDENT-NOTES' not in locked.text  # the fee lock still applies
    site.run("UPDATE student_batches SET status = 'dropped' WHERE student_id = 1")
    assert site.client(student=1).get(day).status_code == 404
    site.run("UPDATE student_batches SET status = 'completed' WHERE student_id = 1")
    assert site.client(student=1).get(day).status_code == 200
    assert post(admin, '/attendance/batches/1/delete').status_code == 302
    assert site.rows('SELECT status FROM batches WHERE id = 1') == [{'status': 'cancelled'}]
    assert site.client(student=1).get(day).status_code == 404


def test_batch_page_works_when_the_date_cannot_be_saved(site, today, monkeypatch):
    admin = site.imported()
    switch(site.client(staff=32), 'open')

    def broken(conn):
        raise RuntimeError('invented failure')
    with monkeypatch.context() as patch:
        patch.setattr(service, 'record_batch_ends', broken)
        mark_batch(admin, 'completed')
    student = site.client(student=1)
    assert student.get(f'{STUDENT}/day/1').status_code == 404
    admin.get('/attendance/batches')
    assert student.get(f'{STUDENT}/day/1').status_code == 200


def test_today_is_the_date_in_india(monkeypatch):
    from datetime import datetime, timezone

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2027, 1, 31, 19, 0, tzinfo=timezone.utc).astimezone(tz)
    monkeypatch.setattr(service, 'datetime', Clock)
    assert service.today_india() == date(2027, 2, 1)


def test_printed_demo_logins_work(site):
    printed = demo.login_text('sample.zip')
    staff, student = printed.split('STUDENT LOGIN')
    logins = [(staff, 'Admin', 'username'), (staff, 'Trainer', 'username'), (student, 'Student1', 'student_code'),
              (student, 'Student2', 'student_code'), (student, 'Student3', 'student_code')]
    site.app.wsgi_app = demo.use_demo_address(site.app.wsgi_app)
    for block, person, field in logins:
        value = dict(re.findall(r'^  (\w+):\s+(\S+)', block, re.MULTILINE))
        host, path = re.fullmatch(r'http://([^/:]+):\d+(/.*)', value['Address']).groups()
        browser = site.client(host=host)
        response = post(browser, path, {field: value[person], 'password': value['Password']})
        assert response.status_code == 302 and response.location.endswith('/dashboard'), person
        assert browser.get(response.location).status_code == 200
        # The address that Windows users often try refuses staff, so the demo leads away from it.
        for wrong in ('127.0.0.1', 'localhost'):
            assert site.client(host=f'{wrong}:{demo.PORT}').get(path).location == value['Address']


# ---------------------------------------------------------------- new courses only

OLD_TEACH = '/lms_admin/batch/{}/teach'


def add_old_chapter(site, program):
    site.run("INSERT INTO lms_master_chapters (id, institute_id, title, created_at) VALUES (?, 1, 'Old chapter', 'x')", program)
    site.run("""INSERT INTO lms_master_topics (id, institute_id, master_chapter_id, title, created_at)
                VALUES (?, 1, ?, 'Old topic', 'x')""", program, program)
    site.run("INSERT INTO lms_program_chapters (program_id, master_chapter_id, created_at) VALUES (?, ?, 'x')", program, program)


def give_program(site, student, program):
    site.run("INSERT INTO lms_student_program_access (student_id, program_id, created_at) VALUES (?, ?, 'x')", student, program)


def test_dashboard_card_and_menu_follow_the_kind_of_course(site):
    add_old_chapter(site, 2)
    before = {n: site.client(student=n).get('/student/dashboard').text for n in (1, 5)}
    assert all('My Course Days' not in page and 'Chapters' in page for page in before.values())
    site.imported()
    card = f'href="{STUDENT}"'
    new = site.client(student=1).get('/student/dashboard').text
    assert card in new and '3 Days' in new and 'Chapters' not in new and 'href="/student/course-days"' in new
    assert '/student/program/1"' not in new
    old = site.client(student=5).get('/student/dashboard').text
    hide_token = lambda page: re.sub(r'content="[^"]{40,}"|value="[^"]{40,}"', '', page)
    assert hide_token(old) == hide_token(before[5])  # an old course sees exactly the same page
    give_program(site, 5, 1)
    both = site.client(student=5).get('/student/dashboard').text
    assert card in both and '3 Days' in both and '1 Chapters' in both and 'master-topic/2' in both
    assert 'My Course Days' in both


def test_old_batches_keep_the_old_teaching_page(site):
    add_old_chapter(site, 2)
    for who in (31, 32):
        assert site.client(staff=who).get(OLD_TEACH.format(1)).status_code == 200  # before any import
    site.imported()
    trainer, admin = site.client(staff=32), site.client(staff=31)
    for staff in (trainer, admin):
        assert 'Demo Accounts Batch' not in staff.get('/course-delivery').text
        old = staff.get(OLD_TEACH.format(5))
        assert old.status_code == 200 and 'Old topic' in old.text
        message = staff.get('/course-delivery/batch/5')
        assert message.status_code == 200 and 'old course' in message.text and OLD_TEACH.format(5) in message.text
        assert staff.get(OLD_TEACH.format(1)).location == '/course-delivery/batch/1'
        assert staff.get(OLD_TEACH.format(1) + '?program_id=1').location == '/course-delivery/batch/1/course/1'
        assert staff.get('/course-delivery/batch/1').location == '/course-delivery/batch/1/course/1'
        assert staff.get(OLD_TEACH.format(1) + '?show_students=1').status_code == 200
        assert staff.get(OLD_TEACH.format(3)).location == '/course-delivery/batch/3'  # no trainer
    assert trainer.get('/course-delivery/batch/2').status_code == 404  # the batch of another trainer
    assert site.client(student=1).get('/course-delivery/batch/1').status_code == 404


def test_batch_with_an_old_and_a_new_course_keeps_both_pages(site):
    site.imported()
    site.run("INSERT INTO lms_course_program_map (course_id, program_id) VALUES (1, 2)")
    trainer = site.client(staff=32)
    assert trainer.get(OLD_TEACH.format(1)).status_code == 200
    assert trainer.get(OLD_TEACH.format(1) + '?program_id=2').status_code == 200
    assert trainer.get(OLD_TEACH.format(1) + '?program_id=1').status_code == 302


def test_old_course_is_not_switched_by_mistake(site):
    add_old_chapter(site, 2)
    admin = site.client(staff=31)
    assert 'old course with chapters' in admin.get('/course-delivery/import').text
    summary = upload(admin, demo.sample_files(1), program=2).location
    assert 'This program is an old course' in admin.get(summary).text
    assert post(admin, summary + '/confirm').location == summary  # the box is not ticked
    assert site.rows('SELECT * FROM course_delivery_courses') == []
    assert 'Tick the box' in admin.get(summary).text
    assert post(admin, summary + '/confirm', {'switch_old': '1'}).status_code == 302
    assert len(site.rows('SELECT * FROM course_delivery_courses')) == 1
    again = upload(admin, demo.sample_files(1), program=2).location
    assert 'This program is an old course' not in admin.get(again).text  # it is already a new course


def test_removing_the_package_brings_the_old_pages_back(site, tmp_path):
    add_old_chapter(site, 1)
    student = site.client(student=1)
    before = student.get('/student/dashboard').text
    admin = site.client(staff=31)
    summary = upload(admin, demo.sample_files()).location
    post(admin, summary + '/confirm', {'switch_old': '1'})
    trainer, remove = site.client(staff=32), '/course-delivery/course/1/remove'
    switch(trainer, 'open')
    file_id = site.file_id('Practice_1.zip')
    assert trainer.get(remove).status_code == 404 and post(trainer, remove).status_code == 404
    page = admin.get(remove).text
    assert '1 old chapter.' in page and 'Demo Morning' in page
    assert student.get(f'{STUDENT}/day/1').status_code == 200  # looking at the page changes nothing
    assert post(admin, remove).status_code == 302
    assert statuses(student, STUDENT, f'{STUDENT}/day/1', f'{STUDENT}/file/{file_id}') == [404] * 3
    after = student.get('/student/dashboard').text
    assert 'My Course Days' not in after and '1 Chapters' in after and '1 Chapters' in before
    assert trainer.get(OLD_TEACH.format(1)).status_code == 200 and trainer.get(DAY.format(1, 1)).status_code == 404
    assert stored_files(tmp_path) == [] and len(site.rows('SELECT * FROM course_delivery_openings')) == 1
    summary = upload(admin, demo.sample_files()).location
    post(admin, summary + '/confirm', {'switch_old': '1'})
    assert student.get(STUDENT).status_code == 200 and student.get(f'{STUDENT}/day/1').status_code == 404


def test_old_pages_work_without_the_new_tables(site):
    for table in ('courses', 'days', 'openings'):
        site.run(f'DROP TABLE course_delivery_{table}')
    page = site.client(student=1).get('/student/dashboard')
    assert page.status_code == 200 and 'My Course Days' not in page.text
    assert site.client(staff=32).get(OLD_TEACH.format(1)).status_code == 200


def test_trainer_file_may_repeat_its_day_and_title():
    files = demo.sample_files(1)
    content = json.loads(files['trainer/day-01.json'])
    files['trainer/day-01.json'] = json.dumps({'day': 1, 'title': 'Demo day 1', **content})
    assert CoursePackage(demo.build_package(files)).days[0]['trainer']['answers']
    files['trainer/day-01.json'] = json.dumps({'day': 2, **content})
    refuse(files, 'another day')


def test_demo_data_and_restart_note(tmp_path, monkeypatch):
    previous = notification_db._engine
    demo.isolate(tmp_path, monkeypatch.setattr)
    monkeypatch.setitem(sys.modules, 'course_delivery_demo_test_app', None)
    app = demo.load_app('course_delivery_demo_test_app')
    app.config['TESTING'] = True
    with app.app_context():
        second = demo.sample_files(1)
        second['package.json']['course'] = 'Demo Second Course'
        demo.seed_demo([('a.zip', demo.build_package(demo.sample_files(3))), ('b.zip', demo.build_package(second))])
    demo.watch_code(app)
    site = Site(app)
    paid, locked, old = (site.client(student=n) for n in (1, 2, 3))
    assert statuses(paid, f'{STUDENT}/day/1', f'{STUDENT}/day/2') == [200, 404]
    page = paid.get('/student/dashboard').text
    assert '3 Days' in page and '1 Days' in page
    assert locked.get(f'{STUDENT}/day/1').status_code == 302
    assert 'temporarily restricted' in locked.get('/student/profile').text
    page = old.get('/student/dashboard').text
    assert '1 Chapters' in page and '2 Topics' in page and 'My Course Days' not in page
    assert 'Demo old topic one' in old.get('/student/program/2', follow_redirects=True).text
    admin = site.client(staff=31)
    for number in (1, 2, 3):
        assert f'DEMO-INV-{number}' in admin.get(f'/billing/invoice/{number}').text
    for person, client in {'student': paid, 'locked': locked, 'old': old}.items():
        for path in ('profile', 'leave/apply', 'leave/history'):
            assert client.get(f'/student/{path}').status_code == 200, (person, path)
    for path in ('/lms_admin/master/topic/1/assignments', '/attendance/dashboard', '/billing/receipts'):
        assert admin.get(path).status_code == 200, path
    assert 'start the demo again' not in page
    monkeypatch.setattr(demo, 'code_state', lambda: 0)
    assert 'start the demo again' in old.get('/student/dashboard').text
    if notification_db._engine is not None and notification_db._engine is not previous:
        notification_db._engine.dispose()


def test_menu_links_and_demo_mode(site):
    site.imported()
    assert 'href="/student/course-days"' in site.client(student=1).get('/student/dashboard').text
    admin = site.client(staff=31)
    assert 'href="/course-delivery"' in admin.get('/course-delivery').text
    admin.get('/lms_admin/demo/launch')
    assert admin.get(STUDENT).status_code == 404


def test_mysql_migration_has_the_same_columns_as_sqlite(site):
    sql = (ROOT / 'migrations' / '20270101_course_delivery.sql').read_text(encoding='utf-8')
    tables = re.findall(r'CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\) ENGINE', sql, re.DOTALL)
    assert len(tables) == 8
    for table, body in tables:
        columns = [line.split()[0] for line in body.strip().splitlines() if line.split()[0].islower()]
        assert columns == [row['name'] for row in site.rows(f'PRAGMA table_info({table})')]
